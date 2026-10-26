"""FlowDeck 运行管控与邮件渠道验证脚本（verify_e2e.py 的新功能续篇）。

用法：python scripts/verify_runtime.py
结构参照 verify_e2e.py：子进程起真实 HTTP 服务 + httpx 全链路断言 +
临时目录隔离 DB/storage（结束自动清理）。

覆盖矩阵（承接 verify_e2e 的 T01-T24）：
25  Kill API：运行中 run 停止 -> FAILED（cancelled by user）+ task 留痕
26  任务级超时：task.timeout_seconds 到点任务失败、run FAILED
27  并发策略 skip：上次未结束 -> 本次 SKIPPED 留痕（默认策略）
28  并发策略 cancel_previous：旧 run 被 kill，新 run 正常完成
29  并发策略 parallel：两个 run 并行各自成功（原行为保留）
30  崩溃恢复：RUNNING/PENDING 僵尸 run 重启后被标记 FAILED（进程中断）
31  邮件渠道门控：未启用 SMTP 时 email 规则 422 / webhook 规则不受影响
32  邮件渠道真实发送：SMTP 配置后 email 规则经本地 SMTP 服务器送达
33  SMTP 关闭回归：停用后 email 规则改/建被拒，engine 跳过不报错
"""

import json
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
from datetime import datetime
from pathlib import Path

import httpx

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

ROOT = Path(__file__).resolve().parent.parent
TMP = Path(tempfile.mkdtemp(prefix="flowdeck_runtime_"))
PORT = 8790
BASE = f"http://127.0.0.1:{PORT}"

# ---- 环境隔离（必须在 import flowdeck 之前设置）----
os.environ["FLOWDECK_DATABASE_URL"] = f"sqlite:///{(TMP / 'runtime.db').as_posix()}"
os.environ["FLOWDECK_STORAGE_DIR"] = str(TMP / "storage")
os.environ["FLOWDECK_CONFIG"] = str(TMP / "no-such-config.yaml")

RESULTS = {"pass": 0, "fail": 0}
FAILURES = []


def check(name: str, cond, detail: str = "") -> None:
    if cond:
        RESULTS["pass"] += 1
        print(f"  [PASS] {name}")
    else:
        RESULTS["fail"] += 1
        FAILURES.append(f"{name} {detail}")
        print(f"  [FAIL] {name}  {detail}")


# ---------------------------------------------------------------------------
# 本地迷你 SMTP 服务器：捕获 DATA 内容（验证邮件渠道真实发送）
# ---------------------------------------------------------------------------
SMTP_MESSAGES: list = []


class MiniSMTPServer(threading.Thread):
    """一次处理一个连接的极简 SMTP（无 TLS、无认证），供 smtplib.sendmail 投递。"""

    daemon = True

    def __init__(self):
        super().__init__(daemon=True)
        self.sock = socket.socket()
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(4)
        self.port = self.sock.getsockname()[1]
        self.running = True

    def run(self):
        while self.running:
            try:
                conn, _ = self.sock.accept()
            except OSError:
                return
            try:
                self._handle(conn)
            except Exception as exc:  # 记录但不中断服务
                SMTP_MESSAGES.append({"_error": str(exc)})
            finally:
                try:
                    conn.close()
                except OSError:
                    pass

    def _recvline(self, conn, fbuf):
        while b"\r\n" not in fbuf[0]:
            chunk = conn.recv(4096)
            if not chunk:
                raise ConnectionError("client closed")
            fbuf[0] += chunk
        line, fbuf[0] = fbuf[0].split(b"\r\n", 1)
        return line

    def _handle(self, conn):
        fbuf = [b""]

        def reply(code, text=""):
            conn.sendall(f"{code} {text}\r\n".encode())

        def reply_ok():
            conn.sendall(b"250 ok\r\n")

        reply(220, "mini-smtp ready")
        data_mode = False
        data_buf = b""
        while True:
            line = self._recvline(conn, fbuf)
            if data_mode:
                if line == b".":
                    SMTP_MESSAGES.append({"data": data_buf.decode("utf-8", "replace")})
                    data_mode = False
                    data_buf = b""
                    reply_ok()
                else:
                    data_buf += line + b"\r\n"
                continue
            cmd = line[:4].upper()
            if cmd == b"EHLO" or cmd == b"HELO":
                conn.sendall(b"250-mini-smtp\r\n250 OK\r\n")
            elif cmd == b"MAIL" or cmd == b"RCPT":
                reply_ok()
            elif cmd == b"DATA":
                conn.sendall(b"354 end with .\r\n")
                data_mode = True
            elif cmd == b"QUIT":
                conn.sendall(b"221 bye\r\n")
                return
            else:
                reply_ok()

    def stop(self):
        self.running = False
        try:
            self.sock.close()
        except OSError:
            pass


# ---------------------------------------------------------------------------
# 测试应用（动态生成到 TMP，隔离于仓库目录之外）
# ---------------------------------------------------------------------------
APP_SOURCE = r'''"""FlowDeck runtime 验证应用（verify_runtime.py 动态生成）。"""
import asyncio
from time import sleep

from flowdeck import register_pipeline, task


@task
async def rt_slow_task():
    await asyncio.sleep(6)
    return {"ok": True}


register_pipeline(id="rt_slow", tasks=[rt_slow_task])


@task(retries=0, timeout_seconds=0.5)
async def rt_timeout_task():
    await asyncio.sleep(3)
    return {"ok": True}


register_pipeline(id="rt_tasktimeout", tasks=[rt_timeout_task])


@task
async def rt_step_task():
    await asyncio.sleep(2)
    return {"ok": True}


# 默认并发策略 skip（不显式配置，验证默认值）
register_pipeline(id="rt_skip", tasks=[rt_step_task])
register_pipeline(id="rt_cancel", tasks=[rt_step_task], concurrency="cancel_previous")
register_pipeline(id="rt_parallel", tasks=[rt_step_task], concurrency="parallel")


@task
async def rt_mailfail_task():
    raise RuntimeError("邮件渠道验证：必失败任务")


register_pipeline(id="rt_mailfail", tasks=[rt_mailfail_task])


if __name__ == "__main__":
    import uvicorn

    uvicorn.run("flowdeck:get_app", host="127.0.0.1", port=__PORT__, factory=True)
'''

APP_PATH = TMP / "runtime_app.py"
APP_PATH.write_text(APP_SOURCE.replace("__PORT__", str(PORT)), encoding="utf-8")


# ---------------------------------------------------------------------------
# 服务进程管理（同 verify_e2e.Service）
# ---------------------------------------------------------------------------
class Service:
    def __init__(self):
        self.proc = None
        self._log_file = None
        self.log_path = TMP / "server1.log"

    def start(self, log_suffix=""):
        self.log_path = TMP / f"server{log_suffix or '1'}.log"
        self._log_file = open(self.log_path, "a", encoding="utf-8", errors="replace")
        self.proc = subprocess.Popen(
            [sys.executable, str(APP_PATH)],
            cwd=str(TMP),
            env=os.environ.copy(),
            stdout=self._log_file,
            stderr=subprocess.STDOUT,
        )
        deadline = time.time() + 30
        while time.time() < deadline:
            if self.proc.poll() is not None:
                raise RuntimeError(f"服务进程提前退出 code={self.proc.returncode}")
            try:
                if httpx.get(f"{BASE}/api/health", timeout=2).status_code == 200:
                    return
            except httpx.HTTPError:
                pass
            time.sleep(0.3)
        self.stop()
        raise RuntimeError("服务 30s 未就绪")

    def stop(self):
        if self.proc is not None and self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait(timeout=5)
        if self._log_file is not None:
            self._log_file.close()
            self._log_file = None

    def log_text(self) -> str:
        try:
            return self.log_path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return ""


# ---------------------------------------------------------------------------
# HTTP 工具（同 verify_e2e）
# ---------------------------------------------------------------------------
def run_pipeline(client, pipeline_id, params=None):
    body = {"params": params} if params is not None else {}
    return client.post(f"/api/pipelines/{pipeline_id}/run", json=body)


def wait_status(client, run_id, statuses, timeout=30) -> dict:
    deadline = time.time() + timeout
    run = {}
    while time.time() < deadline:
        run = client.get(f"/api/runs/{run_id}").json()
        if run.get("status") in statuses:
            break
        time.sleep(0.3)
    return run


def wait_running(client, run_id, timeout=15) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        if client.get(f"/api/runs/{run_id}").json().get("status") == "running":
            return True
        time.sleep(0.2)
    return False


# ---------------------------------------------------------------------------
# T25 Kill API
# ---------------------------------------------------------------------------
def t25_kill(client):
    print("== T25 Kill API：停止运行中的 run ==")
    r = run_pipeline(client, "rt_slow")
    rid = r.json()["run_id"]
    check("T25 触发成功且进入 running", wait_running(client, rid))

    r_kill = client.post(f"/api/runs/{rid}/kill")
    check("T25 kill 返回 killed=true", r_kill.status_code == 200 and r_kill.json().get("killed") is True,
          r_kill.text[:120])

    run = wait_status(client, rid, {"succeeded", "failed"})
    check("T25 run 落 FAILED 终态", run.get("status") == "failed", str(run.get("status")))
    check("T25 run error 注明用户取消", "cancelled by user (kill)" in (run.get("error") or ""),
          (run.get("error") or "")[:80])

    detail = client.get(f"/api/runs/{rid}").json()
    tr = detail["task_runs"][0]
    check("T25 task_run FAILED 且 error 注明 kill",
          tr["status"] == "failed" and "kill" in (tr.get("error") or ""), str(tr))

    r2 = client.post(f"/api/runs/{rid}/kill")
    check("T25 重复 kill 已终态 run -> 422", r2.status_code == 422, f"got {r2.status_code}")
    r3 = client.post("/api/runs/99999999/kill")
    check("T25 kill 不存在 run -> 404", r3.status_code == 404)


# ---------------------------------------------------------------------------
# T26 任务级超时
# ---------------------------------------------------------------------------
def t26_task_timeout(client):
    print("== T26 任务级超时（task.timeout_seconds） ==")
    r = run_pipeline(client, "rt_tasktimeout")
    rid = r.json()["run_id"]
    run = wait_status(client, rid, {"succeeded", "failed"}, timeout=15)
    check("T26 run FAILED", run.get("status") == "failed", str(run.get("status")))
    detail = client.get(f"/api/runs/{rid}").json()
    tr = detail["task_runs"][0]
    check("T26 task error 注明任务超时", "timed out after 0.5s" in (tr.get("error") or ""),
          (tr.get("error") or "")[:80])
    check("T26 run error 与 task 一致（TaskFailure）",
          "timed out after 0.5s" in (run.get("error") or ""), (run.get("error") or "")[:80])


# ---------------------------------------------------------------------------
# T27-T29 并发策略
# ---------------------------------------------------------------------------
def t27_skip(client):
    print("== T27 并发策略 skip（默认） ==")
    ra = run_pipeline(client, "rt_skip").json()["run_id"]
    check("T27 第一个 run 进入 running", wait_running(client, ra))
    rb = run_pipeline(client, "rt_skip").json()["run_id"]

    run_a = wait_status(client, ra, {"succeeded", "failed"})
    run_b = wait_status(client, rb, {"succeeded", "failed", "skipped"})
    check("T27 run A 正常成功", run_a.get("status") == "succeeded")
    check("T27 run B 被 SKIPPED 留痕", run_b.get("status") == "skipped", str(run_b.get("status")))
    check("T27 SKIPPED 原因注明 concurrency=skip",
          "concurrency=skip" in (run_b.get("error") or ""), (run_b.get("error") or "")[:80])


def _overlap_run(client, pipeline_id):
    ra = run_pipeline(client, pipeline_id).json()["run_id"]
    wait_running(client, ra)
    rb = run_pipeline(client, pipeline_id).json()["run_id"]
    return ra, rb


def t28_cancel_previous(client):
    print("== T28 并发策略 cancel_previous ==")
    ra, rb = _overlap_run(client, "rt_cancel")
    run_a = wait_status(client, ra, {"succeeded", "failed"})
    run_b = wait_status(client, rb, {"succeeded", "failed", "skipped"})
    check("T28 旧 run 被取消 FAILED", run_a.get("status") == "failed", str(run_a.get("status")))
    check("T28 旧 run error 注明用户取消", "cancelled by user (kill)" in (run_a.get("error") or ""),
          (run_a.get("error") or "")[:80])
    check("T28 新 run 正常成功", run_b.get("status") == "succeeded", str(run_b.get("status")))


def t29_parallel(client):
    print("== T29 并发策略 parallel（原行为保留） ==")
    ra, rb = _overlap_run(client, "rt_parallel")
    run_a = wait_status(client, ra, {"succeeded", "failed"})
    run_b = wait_status(client, rb, {"succeeded", "failed"})
    check("T29 两个 run 均 SUCCEEDED",
          run_a.get("status") == "succeeded" and run_b.get("status") == "succeeded",
          f"a={run_a.get('status')} b={run_b.get('status')}")


# ---------------------------------------------------------------------------
# T30 崩溃恢复
# ---------------------------------------------------------------------------
def t30_crash_recovery(client, service):
    print("== T30 崩溃恢复：僵尸 run 重启后被标记 FAILED ==")
    # 制造僵尸：rt_slow 正常触发后，不等结束直接重启服务
    ra = run_pipeline(client, "rt_slow").json()["run_id"]
    check("T30 制造 RUNNING 僵尸 run", wait_running(client, ra))

    # 测试进程同一 DB 环境直接造 PENDING 僵尸
    from flowdeck.database import repository
    from flowdeck.schemas import PipelineRunStatus

    zombie_pending = repository.create_pipeline_run(
        pipeline_id="rt_slow", trigger_id="_manual",
        status=PipelineRunStatus.PENDING, start_time=datetime.now(), reason="api",
    )

    service.stop()
    service.start("2")
    print("      服务已重启（同 DB/storage）")

    run = client.get(f"/api/runs/{ra}").json()
    check("T30 RUNNING 僵尸被恢复为 FAILED", run.get("status") == "failed", str(run.get("status")))
    check("T30 error 注明进程中断", "进程中断" in (run.get("error") or ""), (run.get("error") or "")[:60])
    pending = client.get(f"/api/runs/{zombie_pending.id}").json()
    check("T30 PENDING 僵尸被恢复为 FAILED", pending.get("status") == "failed", str(pending.get("status")))

    # 恢复后可正常重跑（服务健康 + 新 run 可完成）
    r = run_pipeline(client, "rt_parallel")
    check("T30 恢复后调度正常（新 run 受理）", r.status_code == 200)
    wait_status(client, r.json()["run_id"], {"succeeded", "failed"})


# ---------------------------------------------------------------------------
# T31-T33 邮件渠道（本地迷你 SMTP 捕获）
# ---------------------------------------------------------------------------
def _wait_smtp(pred, timeout=15):
    """等待并返回第一条满足条件的邮件（返回解码后的 (subject, body, to)）。"""
    import email
    from email import policy

    deadline = time.time() + timeout
    while time.time() < deadline:
        for msg in SMTP_MESSAGES:
            raw = msg.get("data")
            if not raw:
                continue
            try:
                parsed = email.message_from_string(raw, policy=policy.default)
                subject = str(parsed["subject"] or "")
                body = parsed.get_body(preferencelist=("plain",)).get_content()
                to = str(parsed["to"] or "")
            except Exception:
                continue
            if pred(subject, body, to):
                return subject, body, to
        time.sleep(0.3)
    return None


def t31_email_gating(client):
    print("== T31 邮件渠道门控（未启用 SMTP） ==")
    r = client.post("/api/notifications", json={
        "name": "rt-mail-early", "events": ["failed"], "channel": "email",
        "recipients": ["a@b.com"], "webhook_url": "", "template": "json",
    })
    check("T31 未启用 SMTP 时 email 规则 422", r.status_code == 422, f"got {r.status_code} {r.text[:80]}")
    check("T31 422 detail 指引设置页", "设置页" in (r.json().get("detail") or ""), r.text[:120])

    r = client.post("/api/notifications", json={
        "name": "rt-hook-early", "events": ["failed"], "webhook_url": "http://127.0.0.1:9/hook",
        "template": "json",
    })
    check("T31 webhook 规则不受影响（200）", r.status_code == 200, r.text[:80])
    client.delete(f"/api/notifications/{r.json()['id']}")

    r = client.post("/api/notifications", json={
        "name": "rt-hook-empty", "events": ["failed"], "webhook_url": "", "template": "json",
    })
    check("T31 webhook 规则空地址 422", r.status_code == 422, f"got {r.status_code}")


def t32_email_send(client, smtp_server):
    print("== T32 邮件渠道真实发送（本地 SMTP） ==")
    r = client.put("/api/system/settings", json={
        "smtp": {
            "enabled": True, "host": "127.0.0.1", "port": smtp_server.port,
            "security": "none", "username": "flowdeck", "password": "pw",
            "from_addr": "flowdeck@test.local",
        },
    })
    check("T32 SMTP 配置保存 enabled=true",
          r.status_code == 200 and r.json()["smtp"]["enabled"] is True, r.text[:120])

    # 设置页测试邮件
    r = client.post("/api/system/smtp/test", json={"recipient": "tester@test.local"})
    check("T32 设置页测试邮件发送成功", r.status_code == 200 and r.json().get("ok") is True, r.text[:120])
    got = _wait_smtp(lambda s, b, to: "测试邮件" in s or "测试邮件" in b)
    check("T32 测试邮件经本地 SMTP 送达", got is not None)

    # 邮件规则创建 + failed 事件真实投递
    r = client.post("/api/notifications", json={
        "name": "rt-mail", "events": ["failed"], "channel": "email",
        "recipients": ["ops@test.local", "dev@test.local"], "webhook_url": "", "template": "json",
    })
    check("T32 SMTP 启用后 email 规则创建成功", r.status_code == 200, r.text[:120])

    rr = run_pipeline(client, "rt_mailfail")
    rid = rr.json()["run_id"]
    run = wait_status(client, rid, {"succeeded", "failed"})
    check("T32 必失败任务 run FAILED", run.get("status") == "failed")

    got = _wait_smtp(lambda s, b, to: "[FlowDeck]" in s and "rt_mailfail" in (s + b))
    check("T32 failed 事件邮件送达（主题含 pipeline 名）", got is not None)
    if got:
        subject, body, to = got
        check("T32 邮件正文含错误摘要", "邮件渠道验证" in body, body[:200].replace("\r\n", " / "))
        check("T32 邮件收件人正确", "ops@test.local" in to and "dev@test.local" in to, to)

    # 存量回归：webhook 通道与 email 并存互不影响（引擎分派）
    check("T32 服务健康（通知失败不影响主流程）", client.get("/api/health").status_code == 200)


def t33_smtp_disable_regression(client):
    print("== T33 SMTP 关闭回归 ==")
    r = client.put("/api/system/settings", json={"smtp": {"enabled": False}})
    check("T33 SMTP 停用成功", r.status_code == 200 and r.json()["smtp"]["enabled"] is False, r.text[:80])

    rules = client.get("/api/notifications").json()["rules"]
    mail_rule = next(x for x in rules if x["name"] == "rt-mail")
    r = client.put(f"/api/notifications/{mail_rule['id']}", json={
        "name": "rt-mail", "events": ["failed"], "channel": "email",
        "recipients": ["ops@test.local"], "webhook_url": "", "template": "json", "enabled": True,
    })
    check("T33 SMTP 关闭后 email 规则更新被拒 422", r.status_code == 422, f"got {r.status_code}")

    rr = run_pipeline(client, "rt_mailfail")
    rid = rr.json()["run_id"]
    run = wait_status(client, rid, {"succeeded", "failed"})
    check("T33 run 照常到达 FAILED（engine 跳过仅告警）", run.get("status") == "failed")
    check("T33 服务健康", client.get("/api/health").status_code == 200)

    # 清理测试规则
    for rule in client.get("/api/notifications").json()["rules"]:
        if rule.get("source") == "ui":
            client.delete(f"/api/notifications/{rule['id']}")


# ---------------------------------------------------------------------------
# main
# ---------------------------------------------------------------------------
def main() -> int:
    print(f"临时数据目录: {TMP}")
    print(f"隔离环境: FLOWDECK_DATABASE_URL={os.environ['FLOWDECK_DATABASE_URL']}")

    smtp_server = MiniSMTPServer()
    smtp_server.start()
    print(f"迷你 SMTP 服务器: 127.0.0.1:{smtp_server.port}")

    service = Service()
    client = None
    try:
        print(f"\n== 0. 启动 runtime 验证服务（端口 {PORT}） ==")
        try:
            service.start()
            check("服务 /api/health 就绪", True)
        except RuntimeError as exc:
            check("服务 /api/health 就绪", False, str(exc))
            return 1
        client = httpx.Client(base_url=BASE, timeout=15)

        t25_kill(client)
        t26_task_timeout(client)
        t27_skip(client)
        t28_cancel_previous(client)
        t29_parallel(client)
        t31_email_gating(client)
        t32_email_send(client, smtp_server)
        t33_smtp_disable_regression(client)
        t30_crash_recovery(client, service)
    finally:
        if client is not None:
            client.close()
        service.stop()
        smtp_server.stop()

        import logging as _logging

        _logging.shutdown()
        try:
            import flowdeck.database.base as _base

            _base.get_engine().dispose()
        except Exception:
            pass
        import shutil

        for _ in range(3):
            try:
                shutil.rmtree(TMP)
                break
            except OSError:
                time.sleep(0.5)
        else:
            shutil.rmtree(TMP, ignore_errors=True)

    print(f"\n==== Runtime 验证结果: {RESULTS['pass']} 通过 / {RESULTS['fail']} 失败 ====")
    if FAILURES:
        print("失败项:")
        for item in FAILURES:
            print(f"  - {item}")
    return 0 if RESULTS["fail"] == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
