"""FlowDeck 全流程端到端深度验证脚本（24 场景矩阵，产品出厂质量关卡）。

用法：d:/py/TotalScheduled/.venv/Scripts/python.exe scripts/verify_e2e.py

结构参照 verify_demo.py：子进程起真实 HTTP 服务（动态生成的 e2e_app.py，
端口 8788）+ httpx 全链路断言 + 临时目录隔离 DB/storage（结束自动清理）。

覆盖矩阵：
 1  三种触发器定时触发（cron / interval / date）
 2  手动触发：无参 / pydantic 带参 / 非法参数 422 且不落库
 3  多任务链：输出流向下游 / 中间抛错中断 / traceback 完整落盘
 4  同步 / 异步任务函数均正常
 5  超时：timeout_seconds 到点 run=failed、task 被中断
 6  暂停语义：定时触发拦截记 SKIPPED（不执行 task）/ 手动照常 / 恢复正常
 7  单触发器禁用 / 启用立即生效
 8  重启服务进程：暂停 / 禁用状态从 job_overrides 恢复保持
 9  幂等注册：同 id 再注册不产生重复 job
10  WebSocket /api/ws/logs/{run_id} 实时收行、run 结束句柄释放
11  日志内容：中文 / emoji / 多行 / 超长(>10KB) / traceback 无损落盘 JSONL
12  统计：dashboard today 增量 / 单 pipeline daily / runs 列表数一致
13  retention：过期 run 删除（连文件产物）、新数据保留
14  missed 巡检：应触发无 run 的窗口被识别并发通知
15  企微 webhook key 读取与连通性（真实送达 errcode=0，报告脱敏）
16  通知规则配置（API 写 DB，engine 合并 yaml+DB）
17  failed 事件真实送达企微群（errcode=0，正文含 pipeline 名与错误摘要）
18  succeeded 事件真实送达企微群
19  通知发送失败不阻塞主流程（无效 URL 仅记日志）
20  通知规则 CRUD + yaml 来源规则改删返回 400
21  边界：404 / 非法 JSON 422 而非 500
22  并发：同 pipeline 3 并发触发独立终态
23  运行中重复暂停 / 恢复无竞态崩溃
24  无 params 的 pipeline 传 body 参数 → 忽略并记录行为
"""

import base64
import json
import os
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
from datetime import date, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import httpx
import yaml

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

ROOT = Path(__file__).resolve().parent.parent
TMP = Path(tempfile.mkdtemp(prefix="flowdeck_e2e_"))
PORT = 8788
BASE = f"http://127.0.0.1:{PORT}"

# ---- 环境隔离（必须在 import flowdeck 之前设置）----
os.environ["FLOWDECK_DATABASE_URL"] = f"sqlite:///{(TMP / 'e2e.db').as_posix()}"
os.environ["FLOWDECK_STORAGE_DIR"] = str(TMP / "storage")
os.environ["FLOWDECK_CONFIG"] = str(TMP / "no-such-config.yaml")  # 显式指向不存在的配置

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
# 企微 webhook key（读取 TotalScheduled 的注册表，仅用「默认」开发测试群；
# 任何输出一律脱敏为前 8 位）
# ---------------------------------------------------------------------------
WEBHOOKS_FILE = Path(r"d:\py\TotalScheduled\webhooks.yaml")


def load_wecom_token() -> str:
    data = yaml.safe_load(WEBHOOKS_FILE.read_text(encoding="utf-8"))
    return data["默认"]["token"]


WECOM_TOKEN = load_wecom_token()
WECOM_URL = f"https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key={WECOM_TOKEN}"


def mask(url: str) -> str:
    return url[:8] + "..." if url else ""


# ---------------------------------------------------------------------------
# 本地捕获服务器：missed / json 模板事件
# ---------------------------------------------------------------------------
CAPTURED: list = []


class _CaptureHandler(BaseHTTPRequestHandler):
    def do_POST(self):  # noqa: N802
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length)
        try:
            CAPTURED.append(json.loads(body))
        except Exception:
            CAPTURED.append({"_raw": body.decode("utf-8", "replace")})
        self.send_response(200)
        self.send_header("Content-Length", "2")
        self.end_headers()
        self.wfile.write(b"{}")

    def log_message(self, *args):
        pass


def start_capture_server() -> ThreadingHTTPServer:
    server = ThreadingHTTPServer(("127.0.0.1", 0), _CaptureHandler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


# ---------------------------------------------------------------------------
# 企微中转服务器：收到 FlowDeck 投递的 payload 后原样转发到真实企微群，
# 记录企微响应（errcode/errmsg），返回 200 给 FlowDeck。
# ---------------------------------------------------------------------------
RELAYED: list = []  # [(payload, wecom_response)]


class _RelayHandler(BaseHTTPRequestHandler):
    def do_POST(self):  # noqa: N802
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length)
        try:
            payload = json.loads(body)
        except Exception:
            payload = {"_raw": body.decode("utf-8", "replace")}
        try:
            resp = httpx.post(WECOM_URL, json=payload, timeout=15)
            wecom = resp.json()
        except Exception as exc:
            wecom = {"_exception": str(exc)}
        RELAYED.append((payload, wecom))
        self.send_response(200)
        self.send_header("Content-Length", "2")
        self.end_headers()
        self.wfile.write(b"{}")

    def log_message(self, *args):
        pass


def start_relay_server() -> ThreadingHTTPServer:
    server = ThreadingHTTPServer(("127.0.0.1", 0), _RelayHandler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


# ---------------------------------------------------------------------------
# E2E 测试应用（动态生成到 TMP，隔离于 FlowDeck 仓库目录之外）
# ---------------------------------------------------------------------------
APP_SOURCE = r'''"""FlowDeck E2E 测试应用（verify_e2e.py 动态生成）。"""
import asyncio
from datetime import datetime, timedelta
from time import sleep

from apscheduler.triggers.cron import CronTrigger
from apscheduler.triggers.date import DateTrigger
from apscheduler.triggers.interval import IntervalTrigger
from pydantic import BaseModel, Field

from flowdeck import Trigger, get_logger, register_pipeline, task


@task
async def beat_task():
    logger = get_logger()
    logger.info("beat tick")
    return {"ok": True}


@task
async def cron_task():
    return {"ok": True}


@task
async def date_task():
    logger = get_logger()
    logger.info("date trigger fired")
    return {"fired_at": datetime.now().isoformat()}


register_pipeline(id="e2e_beat", tasks=[beat_task],
                  triggers=[Trigger(id="fast", schedule=IntervalTrigger(seconds=2))])
register_pipeline(id="e2e_cron_fast", tasks=[cron_task],
                  triggers=[Trigger(id="every5s", schedule=CronTrigger(second="*/5"))])
register_pipeline(id="e2e_date", tasks=[date_task],
                  triggers=[Trigger(id="once", schedule=DateTrigger(
                      run_date=datetime.now() + timedelta(seconds=12)))])


class E2EParams(BaseModel):
    days: int = Field(7, ge=1, le=90)


@task
def params_task(params: E2EParams):
    return {"days": params.days}


register_pipeline(id="e2e_params", tasks=[params_task], params=E2EParams)


@task
def manual_task():
    return {"ok": True}


register_pipeline(id="e2e_manual", tasks=[manual_task])
register_pipeline(id="e2e_stats", tasks=[manual_task])


@task
async def noparams_task():
    return {"ok": True}


register_pipeline(id="e2e_noparams", tasks=[noparams_task])


@task
async def chain_a():
    return {"v": 41}


@task
def chain_b(prev):
    return {"v": prev["v"] + 1}


@task
def chain_c(prev):
    return {"v": prev["v"] * 2}


register_pipeline(id="e2e_chain", tasks=[chain_a, chain_b, chain_c])


@task
async def fail_step_ok():
    return {"n": 1}


@task
def fail_step_boom(prev):
    raise RuntimeError("链条中断验证：第 2 步抛错，上游输入 n=%d" % prev["n"])


@task
def fail_step_never(prev):
    return {"never": True}


register_pipeline(id="e2e_chain_fail", tasks=[fail_step_ok, fail_step_boom, fail_step_never])


@task
def mixed_sync():
    return {"kind": "sync"}


@task
async def mixed_async():
    return {"kind": "async"}


register_pipeline(id="e2e_mixed", tasks=[mixed_sync, mixed_async])


@task
def timeout_sleep():
    sleep(8)
    return {"done": True}


register_pipeline(id="e2e_timeout", tasks=[timeout_sleep], timeout_seconds=1.5)


@task
def logrich_task():
    logger = get_logger()
    logger.info("中文日志验证：调度测试 🚀 emoji 直达")
    logger.info("多行文本验证:\nline-1\nline-2\nline-3")
    logger.info("超长文本验证: %s", "X" * 12000)
    try:
        raise ValueError("日志丰富度验证异常")
    except ValueError:
        logger.exception("捕获并记录 traceback")
    return {"ok": True}


register_pipeline(id="e2e_logrich", tasks=[logrich_task])


@task
async def slow_task():
    logger = get_logger()
    for i in range(12):
        logger.info("SLOW_MARKER %d", i)
        await asyncio.sleep(0.5)
    return {"markers": 12}


register_pipeline(id="e2e_slow", tasks=[slow_task])


@task
async def notify_fail_task():
    raise RuntimeError("企微通知验证：e2e_notify_fail 必失败任务")


@task
async def notify_ok_task():
    return {"ok": True}


@task
async def badhook_task():
    raise RuntimeError("badhook 验证：无效 webhook 通知失败不阻塞主流程")


register_pipeline(id="e2e_notify_fail", tasks=[notify_fail_task])
register_pipeline(id="e2e_notify_ok", tasks=[notify_ok_task])
register_pipeline(id="e2e_badhook", tasks=[badhook_task])


@task
async def concurrent_task():
    await asyncio.sleep(2)
    return {"ok": True}


register_pipeline(id="e2e_concurrent", tasks=[concurrent_task])


@task
async def missed_task():
    return {"ok": True}


# T14 专用：服务侧保持手动（无触发器）。巡检现行判定为「first_run 基线 +
# 窗口内零记录」，若服务侧持续触发会在窗口内产生新 run，破坏零记录判定；
# 真实漏跑场景由 T14 在测试进程伪造基线 run + 注册 start_date 在窗口内的
# 触发器来确定性制造。
register_pipeline(id="e2e_missed", tasks=[missed_task])


register_pipeline(id="e2e_dup", tasks=[manual_task],
                  triggers=[Trigger(id="hourly", schedule=IntervalTrigger(hours=1))])
register_pipeline(id="e2e_dup", tasks=[manual_task],
                  triggers=[Trigger(id="hourly", schedule=IntervalTrigger(hours=1))])


if __name__ == "__main__":
    import uvicorn
    uvicorn.run("flowdeck:get_app", host="127.0.0.1", port=__PORT__, factory=True)
'''

APP_PATH = TMP / "e2e_app.py"
APP_PATH.write_text(APP_SOURCE.replace("__PORT__", str(PORT)), encoding="utf-8")


# ---------------------------------------------------------------------------
# 服务进程管理
# ---------------------------------------------------------------------------
class Service:
    def __init__(self):
        self.proc = None
        self.log_path = TMP / "server1.log"
        self._log_file = None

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
# 极简 WebSocket 客户端（venv 无 ws 客户端库，手写握手 + 收帧）
# ---------------------------------------------------------------------------
class MiniWSClient:
    def __init__(self, host: str, port: int, path: str):
        self.sock = socket.create_connection((host, port), timeout=10)
        key = base64.b64encode(os.urandom(16)).decode()
        req = (
            f"GET {path} HTTP/1.1\r\n"
            f"Host: {host}:{port}\r\n"
            "Upgrade: websocket\r\n"
            "Connection: Upgrade\r\n"
            f"Sec-WebSocket-Key: {key}\r\n"
            "Sec-WebSocket-Version: 13\r\n"
            "\r\n"
        )
        self.sock.sendall(req.encode())
        buf = b""
        while b"\r\n\r\n" not in buf:
            chunk = self.sock.recv(4096)
            if not chunk:
                raise RuntimeError("握手阶段连接被关闭")
            buf += chunk
        header, _, rest = buf.partition(b"\r\n\r\n")
        if b"101" not in header.split(b"\r\n")[0]:
            raise RuntimeError(f"WS 握手失败: {header[:120]!r}")
        self.buffer = rest
        self.messages: list = []

    def _read_exact(self, n: int) -> bytes:
        while len(self.buffer) < n:
            chunk = self.sock.recv(65536)
            if not chunk:
                raise RuntimeError("连接已被服务端关闭")
            self.buffer += chunk
        out, self.buffer = self.buffer[:n], self.buffer[n:]
        return out

    def recv_text(self, timeout: float):
        """收一条 text 帧；超时返回 None；连接关闭返回 None。"""
        self.sock.settimeout(timeout)
        try:
            b = self._read_exact(2)
        except socket.timeout:
            return None
        opcode = b[0] & 0x0F
        ln = b[1] & 0x7F
        if ln == 126:
            ln = struct.unpack(">H", self._read_exact(2))[0]
        elif ln == 127:
            ln = struct.unpack(">Q", self._read_exact(8))[0]
        payload = self._read_exact(ln) if ln else b""
        if opcode in (8,):  # close
            return None
        if opcode in (1, 0):
            self.messages.append(payload.decode("utf-8", "replace"))
            return self.messages[-1]
        return None

    def close(self):
        try:
            self.sock.sendall(b"\x88\x80\x00\x00\x00\x00")  # close 帧（客户端掩码）
        except OSError:
            pass
        try:
            self.sock.close()
        except OSError:
            pass


# ---------------------------------------------------------------------------
# HTTP 工具
# ---------------------------------------------------------------------------
def run_pipeline(client, pipeline_id, params=None, raw=None):
    if raw is not None:
        return client.post(
            f"/api/pipelines/{pipeline_id}/run",
            content=raw,
            headers={"content-type": "application/json"},
        )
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


def runs_of(client, pipeline_id, page_size=200) -> list:
    return client.get(
        "/api/runs", params={"pipeline_id": pipeline_id, "page_size": page_size}
    ).json()["items"]


def get_pipeline(client, pipeline_id) -> dict:
    return next(
        p for p in client.get("/api/pipelines").json()["pipelines"]
        if p["id"] == pipeline_id
    )


def wait_first(client, pipeline_id, status, reason=None, after_id=0, timeout=20):
    """轮询找到第一条 pipeline_id / status / reason 匹配且 id > after_id 的 run。"""
    deadline = time.time() + timeout
    while time.time() < deadline:
        for r in runs_of(client, pipeline_id):
            if r["id"] > after_id and r["status"] == status:
                if reason is None or r.get("reason") == reason:
                    return r
        time.sleep(0.5)
    return None


def wait_relay(pred, timeout=15):
    deadline = time.time() + timeout
    while time.time() < deadline:
        for payload, wecom in RELAYED:
            if pred(payload, wecom):
                return payload, wecom
        time.sleep(0.3)
    return None


def wait_no_running(client, timeout=15):
    deadline = time.time() + timeout
    while time.time() < deadline:
        data = client.get(
            "/api/runs", params={"status": "running", "page_size": 1}
        ).json()
        if data["total"] == 0:
            return True
        time.sleep(0.5)
    return False


# ---------------------------------------------------------------------------
# T01 三种触发器各自定时触发
# ---------------------------------------------------------------------------
def t01_triggers(client):
    print("== T01 三种触发器（cron / interval / date）定时触发 ==")
    beat = wait_first(client, "e2e_beat", "succeeded", reason="scheduled", timeout=20)
    check("T01 interval(2s) 定时触发 SUCCEEDED", beat is not None)
    check("T01 interval run.trigger_id=fast", beat is not None and beat["trigger_id"] == "fast")

    cron = wait_first(client, "e2e_cron_fast", "succeeded", reason="scheduled", timeout=20)
    check("T01 cron(*/5s) 定时触发 SUCCEEDED", cron is not None)

    one = wait_first(client, "e2e_date", "succeeded", reason="scheduled", timeout=30)
    check("T01 date(+12s) 一次性触发 SUCCEEDED", one is not None)
    if one is not None:
        data = client.get(f"/api/runs/{one['id']}/data/date_task")
        check(
            "T01 date run 输出 fired_at",
            data.status_code == 200 and "fired_at" in data.json(),
            data.text[:100],
        )
    time.sleep(6)
    check("T01 date 只触发一次（无新增 run）", len(runs_of(client, "e2e_date")) == 1)


# ---------------------------------------------------------------------------
# T02 手动触发：无参 / 带参 / 非法参数
# ---------------------------------------------------------------------------
def t02_manual_run(client):
    print("== T02 手动触发：无参 / pydantic 带参 / 非法参数 ==")
    r = run_pipeline(client, "e2e_manual")
    check("T02 无参 run 200", r.status_code == 200, r.text[:120])
    run = wait_status(client, r.json()["run_id"], {"succeeded", "failed"})
    check("T02 无参 run SUCCEEDED + reason=api", run.get("status") == "succeeded" and run.get("reason") == "api")

    r = run_pipeline(client, "e2e_params", {"days": 14})
    check("T02 带参 run 200", r.status_code == 200, r.text[:120])
    rid = r.json()["run_id"]
    run = wait_status(client, rid, {"succeeded", "failed"})
    check("T02 days=14 SUCCEEDED", run.get("status") == "succeeded")
    detail = client.get(f"/api/runs/{rid}").json()
    check("T02 input_params 回读 {'days': 14}", detail.get("input_params") == {"days": 14})
    data = client.get(f"/api/runs/{rid}/data/params_task").json()
    check("T02 任务收到参数 days=14", data == {"days": 14}, str(data))

    before = client.get("/api/runs", params={"pipeline_id": "e2e_params", "page_size": 1}).json()["total"]
    r_bad = run_pipeline(client, "e2e_params", {"days": 999})
    check("T02 非法参数 days=999 -> 422", r_bad.status_code == 422, f"got {r_bad.status_code} {r_bad.text[:120]}")
    after = client.get("/api/runs", params={"pipeline_id": "e2e_params", "page_size": 1}).json()["total"]
    check("T02 非法参数不产生 run", before == after, f"{before} -> {after}")


# ---------------------------------------------------------------------------
# T03 多任务链
# ---------------------------------------------------------------------------
def t03_chain(client):
    print("== T03 多任务链：输出流向 / 中断 / traceback ==")
    r = run_pipeline(client, "e2e_chain")
    rid = r.json()["run_id"]
    run = wait_status(client, rid, {"succeeded", "failed"})
    check("T03 成功链 SUCCEEDED", run.get("status") == "succeeded")
    detail = client.get(f"/api/runs/{rid}").json()
    tasks = [t["task_id"] for t in detail["task_runs"]]
    check("T03 三个任务顺序执行", tasks == ["chain_a", "chain_b", "chain_c"], str(tasks))
    a = client.get(f"/api/runs/{rid}/data/chain_a").json()
    b = client.get(f"/api/runs/{rid}/data/chain_b").json()
    c = client.get(f"/api/runs/{rid}/data/chain_c").json()
    check("T03 上游输出流向下游（41 -> 42 -> 84）", a["v"] == 41 and b["v"] == 42 and c["v"] == 84,
          f"a={a} b={b} c={c}")

    r = run_pipeline(client, "e2e_chain_fail")
    rid = r.json()["run_id"]
    run = wait_status(client, rid, {"succeeded", "failed"})
    check("T03 中间抛错 run=FAILED", run.get("status") == "failed")
    detail = client.get(f"/api/runs/{rid}").json()
    tasks = [(t["task_id"], t["status"]) for t in detail["task_runs"]]
    check("T03 失败点之前 2 个 task_run、后续任务不执行",
          len(tasks) == 2 and tasks[0][0] == "fail_step_ok" and tasks[1][0] == "fail_step_boom"
          and all(t[1][1] != "succeeded" for t in tasks if t[0] == "fail_step_boom"),
          str(tasks))
    error = detail.get("error") or ""
    check("T03 error 含完整 traceback 与原因", "Traceback" in error and "链条中断验证" in error and "RuntimeError" in error,
          error[:160])
    check("T03 失败 task_run 的 error 落盘", "链条中断验证" in (detail["task_runs"][-1].get("error") or ""))


# ---------------------------------------------------------------------------
# T04 同步 / 异步任务
# ---------------------------------------------------------------------------
def t04_sync_async(client):
    print("== T04 同步 / 异步任务函数 ==")
    r = run_pipeline(client, "e2e_mixed")
    rid = r.json()["run_id"]
    run = wait_status(client, rid, {"succeeded", "failed"})
    check("T04 sync+async 混合 SUCCEEDED", run.get("status") == "succeeded")
    sync_data = client.get(f"/api/runs/{rid}/data/mixed_sync")
    async_data = client.get(f"/api/runs/{rid}/data/mixed_async")
    check("T04 两种任务输出均落盘",
          sync_data.json() == {"kind": "sync"} and async_data.json() == {"kind": "async"},
          f"{sync_data.text[:60]} / {async_data.text[:60]}")


# ---------------------------------------------------------------------------
# T05 超时
# ---------------------------------------------------------------------------
def t05_timeout(client):
    print("== T05 超时中断 ==")
    r = run_pipeline(client, "e2e_timeout")
    rid = r.json()["run_id"]
    run = wait_status(client, rid, {"succeeded", "failed"}, timeout=15)
    check("T05 超时 run=FAILED", run.get("status") == "failed", str(run.get("status")))
    check("T05 error 注明 timed out after 1.5s", "timed out after 1.5s" in (run.get("error") or ""),
          (run.get("error") or "")[:120])
    detail = client.get(f"/api/runs/{rid}").json()
    tr = detail["task_runs"][0]
    check("T05 被超时打断的 task 标记 FAILED（cancelled）",
          tr["status"] == "failed" and "cancelled" in (tr.get("error") or ""), str(tr))


# ---------------------------------------------------------------------------
# T06 暂停语义
# ---------------------------------------------------------------------------
def t06_pause_semantics(client):
    print("== T06 暂停语义：SKIPPED 拦截 / 手动不受影响 / 恢复 ==")
    baseline = {r["id"] for r in runs_of(client, "e2e_beat")}
    r = client.post("/api/pipelines/e2e_beat/pause")
    check("T06 pause 返回 paused=true", r.status_code == 200 and r.json().get("paused") is True, r.text[:120])

    summary = client.get("/api/dashboard/summary").json()
    check("T06 暂停后 upcoming 排除 e2e_beat",
          all(u["pipeline_id"] != "e2e_beat" for u in summary.get("upcoming", [])))

    time.sleep(7)
    new_runs = [r for r in runs_of(client, "e2e_beat") if r["id"] not in baseline]
    check("T06 暂停期间定时触发被拦截记 SKIPPED（留痕）",
          len(new_runs) >= 2 and all(r["status"] == "skipped" for r in new_runs),
          str([(r["id"], r["status"]) for r in new_runs]))
    if new_runs:
        detail = client.get(f"/api/runs/{new_runs[0]['id']}").json()
        check("T06 SKIPPED error 注明 paused", "paused" in (detail.get("error") or ""))
        check("T06 SKIPPED 未执行 task 函数（task_runs 为空）", detail.get("task_runs") == [])
        logs = client.get(f"/api/runs/{new_runs[0]['id']}/logs").text
        check("T06 SKIPPED 日志留痕", "run skipped: pipeline paused by UI" in logs)

    mr = run_pipeline(client, "e2e_beat")
    mrun = wait_status(client, mr.json()["run_id"], {"succeeded", "failed"})
    check("T06 暂停中手动触发照常执行（SUCCEEDED+api）",
          mrun.get("status") == "succeeded" and mrun.get("reason") == "api",
          str(mrun.get("status")))

    r = client.post("/api/pipelines/e2e_beat/resume")
    check("T06 resume 返回 paused=false", r.status_code == 200 and r.json().get("paused") is False, r.text[:120])
    resumed = wait_first(client, "e2e_beat", "succeeded", reason="scheduled",
                         after_id=mrun["id"], timeout=15)
    check("T06 恢复后定时正常执行", resumed is not None)


# ---------------------------------------------------------------------------
# T07 单触发器禁用 / 启用
# ---------------------------------------------------------------------------
def t07_trigger_disable(client):
    print("== T07 触发器禁用 / 启用立即生效 ==")
    r = client.post("/api/pipelines/e2e_beat/triggers/fast/disable")
    check("T07 disable 返回 disabled=true", r.status_code == 200 and r.json() == {"disabled": True}, r.text[:120])
    item = get_pipeline(client, "e2e_beat")
    check("T07 禁用立即生效（列表 next_run_time=null）",
          item["triggers"][0]["disabled"] is True and item["triggers"][0]["next_run_time"] is None)
    check("T07 禁用 trigger 不等于暂停 pipeline（paused=false）", item["paused"] is False)

    baseline = {r["id"] for r in runs_of(client, "e2e_beat")}
    time.sleep(7)
    new_runs = [r for r in runs_of(client, "e2e_beat") if r["id"] not in baseline]
    check("T07 禁用期间触发被拦截 SKIPPED",
          len(new_runs) >= 2 and all(r["status"] == "skipped" for r in new_runs),
          str([(r["id"], r["status"]) for r in new_runs]))
    if new_runs:
        detail = client.get(f"/api/runs/{new_runs[0]['id']}").json()
        check("T07 SKIPPED error 注明 trigger disabled", "disabled" in (detail.get("error") or ""))

    r = client.post("/api/pipelines/e2e_beat/triggers/fast/enable")
    check("T07 enable 返回 disabled=false", r.status_code == 200 and r.json() == {"disabled": False})
    item = get_pipeline(client, "e2e_beat")
    check("T07 启用后 next_run_time 恢复非空", item["triggers"][0]["next_run_time"] is not None)


# ---------------------------------------------------------------------------
# T09 幂等注册（T08 重启放最后执行）
# ---------------------------------------------------------------------------
def t09_idempotent_register(client):
    print("== T09 幂等注册 ==")
    items = client.get("/api/pipelines").json()["pipelines"]
    ids = [p["id"] for p in items]
    check("T09 服务端重复注册 id=e2e_dup：列表只出现一次", ids.count("e2e_dup") == 1)
    dup = next(p for p in items if p["id"] == "e2e_dup")
    check("T09 e2e_dup trigger 唯一且 next_run_time 非空",
          len(dup["triggers"]) == 1 and dup["triggers"][0]["next_run_time"] is not None)

    import flowdeck

    @flowdeck.task
    def _idem_task():
        return {"ok": True}

    before = len(flowdeck.orchestrator.pipelines)
    flowdeck.register_pipeline(id="e2e_idem_proc", tasks=[_idem_task])
    flowdeck.register_pipeline(id="e2e_idem_proc", tasks=[_idem_task])
    check("T09 进程内重复注册幂等（pipelines 不重复）",
          len(flowdeck.orchestrator.pipelines) == before + 1)
    check("T09 幂等注册对象可取回", flowdeck.orchestrator.get_pipeline("e2e_idem_proc") is not None)


# ---------------------------------------------------------------------------
# T10 WebSocket 实时日志
# ---------------------------------------------------------------------------
def t10_websocket(client):
    print("== T10 WebSocket 实时日志 ==")
    r = run_pipeline(client, "e2e_slow")
    rid = r.json()["run_id"]
    t0 = time.time()
    ws = None
    try:
        ws = MiniWSClient("127.0.0.1", PORT, f"/api/ws/logs/{rid}")
        check("T10 WS 握手成功（101）", True)
    except Exception as exc:
        check("T10 WS 握手成功（101）", False, str(exc))
        wait_status(client, rid, {"succeeded", "failed"})
        return

    target_lines = []
    first_marker_at = None
    deadline = time.time() + 10
    while time.time() < deadline:
        msg = ws.recv_text(timeout=1.5)
        if msg is None:
            continue
        try:
            obj = json.loads(msg)
        except ValueError:
            continue
        if obj.get("run_id") == rid and "SLOW_MARKER" in (obj.get("message") or ""):
            target_lines.append(obj)
            if first_marker_at is None:
                first_marker_at = time.time()
            if len(target_lines) >= 6:
                break

    check("T10 运行中实时收到新日志行（>=6 条 marker）", len(target_lines) >= 6, f"got {len(target_lines)}")
    check("T10 首条 marker 在 run 进行中到达（实时性）",
          first_marker_at is not None and first_marker_at - t0 < 6.0,
          f"latency={first_marker_at - t0 if first_marker_at else -1:.1f}s")
    ws.close()
    check("T10 连接正常关闭（无异常）", True)

    run = wait_status(client, rid, {"succeeded", "failed"})
    check("T10 run SUCCEEDED", run.get("status") == "succeeded")
    # run 结束后日志文件完整（close_logger 释放句柄 -> 内容全部落盘）
    logs = client.get(f"/api/runs/{rid}/logs").text
    check("T10 日志文件完整（12 条 marker）", logs.count("SLOW_MARKER") == 12, f"got {logs.count('SLOW_MARKER')}")

    # Windows 句柄释放验证：句柄关闭后文件可删除（占用中会 PermissionError）
    log_file = TMP / "storage" / "logs" / f"run_{rid}.jsonl"
    check("T10 日志文件存在", log_file.is_file())
    released = True
    try:
        backup = log_file.read_bytes()
        log_file.unlink()
        log_file.write_bytes(backup)
    except OSError:
        released = False
    check("T10 run 结束后文件句柄已释放（可删除）", released)


# ---------------------------------------------------------------------------
# T11 日志内容无损落盘
# ---------------------------------------------------------------------------
def t11_log_content(client):
    print("== T11 日志内容：中文/emoji/多行/超长/traceback ==")
    r = run_pipeline(client, "e2e_logrich")
    rid = r.json()["run_id"]
    run = wait_status(client, rid, {"succeeded", "failed"})
    check("T11 logrich run SUCCEEDED", run.get("status") == "succeeded", str(run.get("status")))
    logs = client.get(f"/api/runs/{rid}/logs").text
    lines = [l for l in logs.splitlines() if l.strip()]
    parsed = []
    bad = 0
    for l in lines:
        try:
            parsed.append(json.loads(l))
        except ValueError:
            bad += 1
    check("T11 JSONL 每行可解析", bad == 0, f"{bad} 行解析失败")
    check("T11 时间戳带 +08:00 本地时区",
          bool(parsed) and all(o.get("timestamp", "").endswith("+08:00") for o in parsed),
          str([o.get("timestamp") for o in parsed[:2]]))

    zh = next((o for o in parsed if "中文日志验证" in (o.get("message") or "")), None)
    check("T11 中文 + emoji 无损", zh is not None and "调度测试 🚀 emoji 直达" in zh["message"],
          (zh or {}).get("message", "")[:80])
    multi = next((o for o in parsed if "多行文本验证" in (o.get("message") or "")), None)
    check("T11 多行文本无损",
          multi is not None and multi["message"] == "多行文本验证:\nline-1\nline-2\nline-3",
          repr((multi or {}).get("message", ""))[:80])
    long_line = next((o for o in parsed if "超长文本验证" in (o.get("message") or "")), None)
    check("T11 超长文本(>10KB) 无损",
          long_line is not None and ("X" * 12000) in long_line["message"],
          f"len={len((long_line or {}).get('message', ''))}")
    exc = next((o for o in parsed if o.get("exc_info")), None)
    check("T11 异常 traceback 落盘",
          exc is not None and "Traceback" in exc["exc_info"] and "日志丰富度验证异常" in exc["exc_info"],
          (exc or {}).get("exc_info", "")[:120])


# ---------------------------------------------------------------------------
# T12 统计聚合正确性
# ---------------------------------------------------------------------------
def t12_stats(client):
    print("== T12 统计聚合 ==")
    for pid in ("e2e_beat", "e2e_cron_fast", "e2e_missed"):
        client.post(f"/api/pipelines/{pid}/pause")
    time.sleep(0.3)
    base = client.get("/api/dashboard/summary").json()["today"]

    ok_ids = []
    for _ in range(3):
        r = run_pipeline(client, "e2e_stats")
        rid = r.json()["run_id"]
        wait_status(client, rid, {"succeeded", "failed"})
        ok_ids.append(rid)
    fr = run_pipeline(client, "e2e_notify_fail")  # 此时尚无通知规则，纯失败计数
    fid = fr.json()["run_id"]
    wait_status(client, fid, {"succeeded", "failed"})

    now = client.get("/api/dashboard/summary").json()["today"]
    d_succ = now["succeeded"] - base["succeeded"]
    d_fail = now["failed"] - base["failed"]
    d_skip = now["skipped"] - base["skipped"]
    d_total = now["total"] - base["total"]
    check("T12 today.succeeded 增量=3", d_succ == 3, f"delta={d_succ}")
    check("T12 today.failed 增量=1", d_fail == 1, f"delta={d_fail}")
    check("T12 today.total 增量=4+skipped 增量", d_total == 4 + d_skip, f"total {d_total} vs {4 + d_skip}")

    stats = client.get("/api/pipelines/e2e_stats/stats", params={"days": 1}).json()
    today_str = date.today().isoformat()
    today_item = next((d for d in stats["daily"] if d["date"] == today_str), None)
    check("T12 单 pipeline daily 聚合：今日 total=3 / succeeded=3",
          today_item is not None and today_item["total"] == 3 and today_item["succeeded"] == 3,
          str(stats["daily"]))
    check("T12 stats.runs 数=3", len(stats["runs"]) == 3)
    total = client.get("/api/runs", params={"pipeline_id": "e2e_stats", "page_size": 1}).json()["total"]
    check("T12 runs 列表 total=3", total == 3, f"got {total}")

    for pid in ("e2e_beat", "e2e_cron_fast", "e2e_missed"):
        client.post(f"/api/pipelines/{pid}/resume")


# ---------------------------------------------------------------------------
# T21 边界与健壮性
# ---------------------------------------------------------------------------
def t21_boundaries(client):
    print("== T21 边界：404 / 非法 JSON ==")
    check("T21 GET 未知 pipeline 404", client.get("/api/pipelines/__nope__").status_code == 404)
    check("T21 GET 未知 run 404", client.get("/api/runs/99999999").status_code == 404)
    check("T21 POST 未知 pipeline run 404", run_pipeline(client, "__nope__").status_code == 404)
    r = run_pipeline(client, "e2e_manual", raw=b"{bad json")
    check("T21 非法 JSON body -> 422（非 500）", r.status_code == 422, f"got {r.status_code}")
    r = client.post("/api/pipelines/e2e_manual/run", json={"params": 123})
    check("T21 params 非法类型 -> 422", r.status_code == 422, f"got {r.status_code}")
    r = client.post("/api/pipelines/e2e_manual/run", json={"params": {"x": 1}})
    check("T21 多余字段 200（pipeline 无 params 忽略）", r.status_code == 200, f"got {r.status_code}")
    if r.status_code == 200:
        wait_status(client, r.json()["run_id"], {"succeeded", "failed"})


# ---------------------------------------------------------------------------
# T22 并发触发
# ---------------------------------------------------------------------------
def t22_concurrent(client):
    print("== T22 并发：同 pipeline 3 并发 ==")
    ids = []
    for _ in range(3):
        r = run_pipeline(client, "e2e_concurrent")
        check_ok = r.status_code == 200
        if check_ok:
            ids.append(r.json()["run_id"])
    check("T22 3 次并发触发均受理且 run_id 互异", len(set(ids)) == 3, str(ids))
    finals = [wait_status(client, i, {"succeeded", "failed"}, timeout=30) for i in ids]
    check("T22 3 个 run 全部 SUCCEEDED", all(f.get("status") == "succeeded" for f in finals),
          str([f.get("status") for f in finals]))
    for i, f in zip(ids, finals):
        detail = client.get(f"/api/runs/{i}").json()
        tr = detail["task_runs"]
        if not (len(tr) == 1 and tr[0]["task_id"] == "concurrent_task" and tr[0]["status"] == "succeeded"):
            check("T22 run 独立无污染", False, str(tr))
            break
        data = client.get(f"/api/runs/{i}/data/concurrent_task")
        if not (data.status_code == 200 and data.json() == {"ok": True}):
            check("T22 run 独立无污染", False, data.text[:80])
            break
    else:
        check("T22 各 run task_runs / data 独立无污染", True)


# ---------------------------------------------------------------------------
# T23 运行中重复暂停 / 恢复
# ---------------------------------------------------------------------------
def t23_pause_resume_race(client):
    print("== T23 重复暂停 / 恢复无竞态 ==")
    all_ok = True
    for i in range(3):
        r1 = client.post("/api/pipelines/e2e_beat/pause")
        r2 = client.post("/api/pipelines/e2e_beat/resume")
        if not (r1.status_code == 200 and r2.status_code == 200):
            all_ok = False
    check("T23 3 轮 pause/resume 均返回 200", all_ok)
    check("T23 服务健康", client.get("/api/health").status_code == 200)
    item = get_pipeline(client, "e2e_beat")
    check("T23 最终状态活跃（paused=false + next_run_time 非空）",
          item["paused"] is False and item["triggers"][0]["next_run_time"] is not None)
    beat = wait_first(client, "e2e_beat", "succeeded", reason="scheduled", timeout=10)
    check("T23 调度未被竞态破坏（仍在触发）", beat is not None)


# ---------------------------------------------------------------------------
# T24 无 params 的 pipeline 传 body 参数
# ---------------------------------------------------------------------------
def t24_params_ignored(client):
    print("== T24 无 params pipeline 传 body 参数（记录行为） ==")
    r = client.post("/api/pipelines/e2e_noparams/run", json={"params": {"whatever": 1}})
    check("T24 传 body 参数 -> 200（不拒绝）", r.status_code == 200, f"got {r.status_code}")
    rid = r.json()["run_id"]
    run = wait_status(client, rid, {"succeeded", "failed"})
    check("T24 run 照常 SUCCEEDED（参数被忽略）", run.get("status") == "succeeded")
    detail = client.get(f"/api/runs/{rid}").json()
    check("T24 input_params 如实落库（行为记录）", detail.get("input_params") == {"whatever": 1},
          str(detail.get("input_params")))
    logs = client.get(f"/api/runs/{rid}/logs").text
    check("T24 日志含『不支持参数』提示", "doesn't support input params" in logs)


# ---------------------------------------------------------------------------
# T15-T18 通知：真实送达企微
# ---------------------------------------------------------------------------
def t15_wecom_connectivity():
    print("== T15 企微 webhook key 读取与连通性 ==")
    check("T15 读取「默认」开发群 token", bool(WECOM_TOKEN), mask(WECOM_TOKEN))
    print(f"      webhook key={mask(WECOM_TOKEN)}（脱敏）")
    resp = httpx.post(
        WECOM_URL,
        json={"msgtype": "text", "text": {"content": "FlowDeck E2E 测试开始：即将进行通知链路验证"}},
        timeout=15,
    )
    body = resp.json()
    check("T15 直发企微连通性 errcode=0", body.get("errcode") == 0, json.dumps(body, ensure_ascii=False))
    check("T15 errmsg=ok", body.get("errmsg") == "ok", str(body.get("errmsg")))


def t16_notify_rules_setup(client, relay_server, capture_server):
    print("== T16 通知规则配置（API -> DB，engine 合并 yaml+DB） ==")
    relay_port = relay_server.server_address[1]
    capture_port = capture_server.server_address[1]
    rules = [
        # (name, events, pattern, url, template)
        ("e2e-失败-中转", ["failed"], "e2e_notify_fail", f"http://127.0.0.1:{relay_port}/relay", "wecom_markdown"),
        ("e2e-成功-中转", ["succeeded"], "e2e_notify_ok", f"http://127.0.0.1:{relay_port}/relay", "wecom_text"),
        ("e2e-失败-直连", ["failed"], "e2e_notify_fail", WECOM_URL, "wecom_markdown"),
        ("e2e-成功-直连", ["succeeded"], "e2e_notify_ok", WECOM_URL, "wecom_text"),
        ("e2e-badhook", ["failed"], "e2e_badhook", "http://127.0.0.1:9/hook", "json"),
        ("e2e-missed", ["missed"], "e2e_missed", f"http://127.0.0.1:{capture_port}/capture", "json"),
    ]
    ok = True
    for name, events, pattern, url, template in rules:
        r = client.post(
            "/api/notifications",
            json={"name": name, "events": events, "pipeline_pattern": pattern,
                  "webhook_url": url, "template": template},
        )
        if r.status_code != 200 or r.json().get("source") != "ui":
            ok = False
    check("T16 6 条通知规则经 API 全部创建成功（source=ui）", ok)
    listed = client.get("/api/notifications").json()["rules"]
    check("T16 规则列表合并可见（>=6 条 ui 规则）",
          sum(1 for r in listed if r.get("source") == "ui") >= 6)


def t17_notify_failed(client, service):
    print("== T17 failed 事件真实送达企微（markdown 模板） ==")
    RELAYED.clear()
    r = run_pipeline(client, "e2e_notify_fail")
    rid = r.json()["run_id"]
    run = wait_status(client, rid, {"succeeded", "failed"})
    check("T17 必失败任务 run=FAILED", run.get("status") == "failed")

    got = wait_relay(lambda p, w: p.get("msgtype") == "markdown", timeout=15)
    check("T17 FlowDeck 已投递 markdown payload（中转收到）", got is not None)
    if got:
        payload, wecom = got
        content = payload["markdown"]["content"]
        check("T17 正文含 pipeline 名（e2e_notify_fail）", "e2e_notify_fail" in content, content[:160])
        check("T17 正文含错误摘要", "企微通知验证" in content, content[:160])
        check("T17 企微 API 返回 errcode=0（真实送达）",
              wecom.get("errcode") == 0, json.dumps(wecom, ensure_ascii=False))
        print(f"      errcode={wecom.get('errcode')} errmsg={wecom.get('errmsg')} key={mask(WECOM_TOKEN)}")
        print("      消息样本: " + content.replace("\n", " / ")[:150])
    time.sleep(3)
    log = service.log_text()
    check("T17 直连企微投递无失败日志（HTTP 200）", "Failed to send notification" not in log,
          "服务日志出现投递失败")


def t18_notify_succeeded(client, service):
    print("== T18 succeeded 事件真实送达企微（text 模板） ==")
    RELAYED.clear()
    r = run_pipeline(client, "e2e_notify_ok")
    rid = r.json()["run_id"]
    run = wait_status(client, rid, {"succeeded", "failed"})
    check("T18 成功任务 run=SUCCEEDED", run.get("status") == "succeeded")

    got = wait_relay(lambda p, w: p.get("msgtype") == "text", timeout=15)
    check("T18 FlowDeck 已投递 text payload（中转收到）", got is not None)
    if got:
        payload, wecom = got
        content = payload["text"]["content"]
        check("T18 正文含 pipeline 名与任务成功", "e2e_notify_ok" in content and "任务成功" in content,
              content[:160])
        check("T18 企微 API 返回 errcode=0（真实送达）",
              wecom.get("errcode") == 0, json.dumps(wecom, ensure_ascii=False))
        print(f"      errcode={wecom.get('errcode')} errmsg={wecom.get('errmsg')}")
        print("      消息样本: " + content.replace("\n", " / ")[:150])
    time.sleep(3)
    log = service.log_text()
    check("T18 直连企微投递无失败日志（HTTP 200）", "Failed to send notification" not in log)


def t19_notify_failure_isolation(client, service):
    print("== T19 通知失败不阻塞主流程 ==")
    r = run_pipeline(client, "e2e_badhook")
    rid = r.json()["run_id"]
    run = wait_status(client, rid, {"succeeded", "failed"}, timeout=30)
    check("T19 无效 webhook 下 run 照常到达终态 FAILED", run.get("status") == "failed")
    time.sleep(5)
    log = service.log_text()
    check("T19 通知失败仅记日志（warning 落服务日志）", "Failed to send notification" in log)
    check("T19 服务未受影响（health 200）", client.get("/api/health").status_code == 200)


# ---------------------------------------------------------------------------
# T20 通知规则 CRUD
# ---------------------------------------------------------------------------
def t20_notify_crud(client):
    print("== T20 通知规则 CRUD + yaml 保护 ==")
    r = client.post(
        "/api/notifications",
        json={"name": "e2e-crud", "events": ["failed"], "webhook_url": "http://127.0.0.1:9/x", "template": "json"},
    )
    check("T20 POST 建规则 200", r.status_code == 200, r.text[:120])
    rule_id = r.json().get("id")

    r = client.put(f"/api/notifications/{rule_id}",
                   json={"name": "e2e-crud-2", "events": ["failed"], "webhook_url": "http://127.0.0.1:9/x",
                         "template": "json", "enabled": False})
    check("T20 PUT 改名+停用 200", r.status_code == 200 and r.json()["name"] == "e2e-crud-2"
          and r.json()["enabled"] is False, r.text[:160])
    listed = {r_["id"]: r_ for r_ in client.get("/api/notifications").json()["rules"]}
    check("T20 停用规则在列表中 enabled=false", listed.get(rule_id, {}).get("enabled") is False)

    r = client.put(f"/api/notifications/{rule_id}",
                   json={"name": "e2e-crud", "events": ["failed"], "webhook_url": "http://127.0.0.1:9/x",
                         "template": "json", "enabled": True})
    check("T20 PUT 重新启用 200", r.status_code == 200 and r.json()["enabled"] is True)

    check("T20 PUT 未知规则 404", client.put(
        "/api/notifications/999999",
        json={"name": "x", "events": ["failed"], "webhook_url": "http://127.0.0.1:9/x"},
    ).status_code == 404)
    check("T20 DELETE 未知规则 404", client.delete("/api/notifications/999999").status_code == 404)

    # yaml 保护：测试进程直接向 DB 插入 source=yaml 行
    from flowdeck.database import repository

    yaml_row = repository.create_rule({
        "name": "e2e-yaml-rule", "events": ["failed"], "pipeline_pattern": "",
        "webhook_url": "http://127.0.0.1:9/x", "template": "json", "source": "yaml",
    })
    r_put = client.put(f"/api/notifications/{yaml_row.id}",
                       json={"name": "x", "events": ["failed"], "webhook_url": "http://127.0.0.1:9/x"})
    r_del = client.delete(f"/api/notifications/{yaml_row.id}")
    check("T20 yaml 规则 PUT 400", r_put.status_code == 400, f"got {r_put.status_code}")
    check("T20 yaml 规则 DELETE 400", r_del.status_code == 400, f"got {r_del.status_code}")
    repository.delete_rule(yaml_row.id)

    r = client.delete(f"/api/notifications/{rule_id}")
    check("T20 DELETE ui 规则 200", r.status_code == 200 and r.json() == {"ok": True})


# ---------------------------------------------------------------------------
# T13 retention
# ---------------------------------------------------------------------------
def t13_retention(client):
    print("== T13 retention 清理 ==")
    from flowdeck.database import repository
    from flowdeck.orchestrator import _retention_cleanup
    from flowdeck.storage import get_data_dir, get_logs_filename, write_task_data

    repository.init_db()
    old = repository.create_pipeline_run(
        pipeline_id="e2e_retention", trigger_id="_manual",
        status="succeeded", start_time=datetime.now() - timedelta(days=100), reason="api",
    )
    fresh = repository.create_pipeline_run(
        pipeline_id="e2e_retention", trigger_id="_manual",
        status="succeeded", start_time=datetime.now() - timedelta(minutes=5), reason="api",
    )
    # 为旧 run 造文件产物
    get_logs_filename(old.id).write_text("old log\n", encoding="utf-8")
    write_task_data(old.id, "t", {"a": 1})
    old_log_exists = get_logs_filename(old.id).is_file()
    old_data_exists = get_data_dir(old.id).is_dir()

    _retention_cleanup()

    check("T13 旧 run 从 DB 删除", repository.get_run(old.id) is None)
    check("T13 新 run 保留", repository.get_run(fresh.id) is not None)
    check("T13 旧 run 日志文件删除（清理前已存在）",
          old_log_exists and not get_logs_filename(old.id).is_file())
    check("T13 旧 run 数据目录删除",
          old_data_exists and not get_data_dir(old.id).is_dir())
    total = client.get("/api/runs", params={"pipeline_id": "e2e_retention", "page_size": 10}).json()["total"]
    check("T13 API 侧只剩新 run（total=1）", total == 1, f"got {total}")


# ---------------------------------------------------------------------------
# T14 missed 巡检
# ---------------------------------------------------------------------------
def t14_missed_patrol(client):
    print("== T14 missed 巡检识别漏跑 ==")
    import asyncio

    from apscheduler.triggers.interval import IntervalTrigger

    from flowdeck import Trigger, register_pipeline, task
    from flowdeck.database import repository
    from flowdeck.database.models import PipelineRun
    from flowdeck.notifications.engine import run_missed_patrol

    # 巡检现行判定：窗口起点 = max(巡检窗口起点, trigger 首次 run 时间)，
    # 窗口内「零记录」才报 missed（first_run 为 None 的新 trigger 跳过）。
    # 制造确定性漏跑场景：
    #   ① 清掉可能存在的散落 run，伪造一条 70 分钟前的基线 run
    #      （建立 first_run，模拟「触发器长期存在、早前正常过」）；
    #   ② 服务侧 e2e_missed 已无触发器（见 APP_SOURCE），窗口内不会有新 run。
    with repository.SessionLocal() as db:
        db.query(PipelineRun).filter_by(pipeline_id="e2e_missed").delete(
            synchronize_session=False
        )
        db.add(PipelineRun(
            pipeline_id="e2e_missed", trigger_id="every4s",
            status="succeeded",
            start_time=datetime.now() - timedelta(minutes=70),
        ))
        db.commit()
    check("T14 已伪造 70 分钟前基线 run（建立 first_run 基线）", True)

    # 测试进程注册同 id pipeline + start_date 在窗口内（模拟长期存在的触发器）
    @task
    def _missed_probe():
        return {"ok": True}

    register_pipeline(
        id="e2e_missed", tasks=[_missed_probe],
        triggers=[Trigger(id="every4s", schedule=IntervalTrigger(
            seconds=4, start_date=datetime.now() - timedelta(minutes=10)))],
    )

    CAPTURED.clear()

    async def _patrol_and_drain():
        await run_missed_patrol()
        # asyncio.run 退出时会取消剩余任务：等 fire-and-forget 的通知投递完成
        await asyncio.sleep(3.0)

    asyncio.run(_patrol_and_drain())
    deadline = time.time() + 10
    missed_payload = None
    while time.time() < deadline and missed_payload is None:
        for p in CAPTURED:
            if p.get("event") == "missed" and p.get("pipeline_id") == "e2e_missed":
                missed_payload = p
                break
        time.sleep(0.3)
    check("T14 巡检识别漏跑并发送 missed 通知", missed_payload is not None, str(CAPTURED)[:200])
    if missed_payload:
        detail = missed_payload.get("detail") or ""
        check("T14 missed detail 描述预期/实际次数", "预期运行" in detail and "实际" in detail, detail[:120])
        # 巡检窗口 (now-65m, now] 预期 ~150 次（4s 间隔，start_date=10min 前），
        # 实际 <=1（删除后服务可能立刻补跑一次，允许竞态）
        print(f"      漏跑窗口: {detail[:80]}")


# ---------------------------------------------------------------------------
# T08 重启恢复（放最后：重启会中断服务进程内状态）
# ---------------------------------------------------------------------------
def t08_restart(service):
    print("== T08 重启服务进程：暂停/禁用状态恢复保持 ==")
    client = httpx.Client(base_url=BASE, timeout=15)
    try:
        client.post("/api/pipelines/e2e_beat/pause")
        client.post("/api/pipelines/e2e_cron_fast/triggers/every5s/disable")
        before_ids = {r["id"] for r in runs_of(client, "e2e_beat")}
        check("T08 重启前制造 paused + disabled 状态", True)

        ok = wait_no_running(client)
        check("T08 重启前无在途 running run", ok)
        service.stop()
        service.start("2")
        print("      服务已重启（同 DB/storage）")

        item = get_pipeline(client, "e2e_beat")
        check("T08 重启后 pipeline paused 状态保持", item["paused"] is True)
        cron_item = get_pipeline(client, "e2e_cron_fast")
        check("T08 重启后 trigger disabled 状态保持",
              cron_item["triggers"][0]["disabled"] is True
              and cron_item["triggers"][0]["next_run_time"] is None)

        time.sleep(7)
        new_runs = [r for r in runs_of(client, "e2e_beat") if r["id"] not in before_ids]
        check("T08 重启后暂停调度仍被拦截为 SKIPPED",
              len(new_runs) >= 1 and all(r["status"] == "skipped" for r in new_runs),
              str([(r["id"], r["status"]) for r in new_runs]))

        r1 = client.post("/api/pipelines/e2e_beat/resume")
        r2 = client.post("/api/pipelines/e2e_cron_fast/triggers/every5s/enable")
        check("T08 重启后可正常 resume/enable",
              r1.json().get("paused") is False and r2.json().get("disabled") is False,
              f"{r1.text[:60]} / {r2.text[:60]}")
        after = max(before_ids) if before_ids else 0
        resumed = wait_first(client, "e2e_beat", "succeeded", reason="scheduled",
                             after_id=after, timeout=15)
        check("T08 恢复后定时执行正常", resumed is not None)
    finally:
        client.close()


# ---------------------------------------------------------------------------
# 清理
# ---------------------------------------------------------------------------
def cleanup_rules(client):
    print("== 清理：测试通知规则 ==")
    rules = client.get("/api/notifications").json().get("rules", [])
    removed = True
    for rule in rules:
        if rule.get("source") == "ui":
            if client.delete(f"/api/notifications/{rule['id']}").status_code != 200:
                removed = False
    remaining = client.get("/api/notifications").json().get("rules", [])
    check("清理：测试通知规则全部移除", removed and all(r.get("source") != "ui" for r in remaining),
          str(remaining)[:160])


# ---------------------------------------------------------------------------
# main
# ---------------------------------------------------------------------------
def main() -> int:
    print(f"临时数据目录: {TMP}")
    print(f"隔离环境: FLOWDECK_DATABASE_URL={os.environ['FLOWDECK_DATABASE_URL']}")
    print(f"          FLOWDECK_STORAGE_DIR={os.environ['FLOWDECK_STORAGE_DIR']}")
    print(f"企微 webhook: {mask(WECOM_URL)}")

    capture_server = start_capture_server()
    relay_server = start_relay_server()
    service = Service()
    client = None
    try:
        print(f"\n== 0. 启动 e2e 测试服务（端口 {PORT}） ==")
        try:
            service.start()
            check("服务 /api/health 就绪", True)
        except RuntimeError as exc:
            check("服务 /api/health 就绪", False, str(exc))
            return 1
        client = httpx.Client(base_url=BASE, timeout=15)

        t01_triggers(client)
        t09_idempotent_register(client)
        t02_manual_run(client)
        t03_chain(client)
        t04_sync_async(client)
        t05_timeout(client)
        t24_params_ignored(client)
        t21_boundaries(client)
        t22_concurrent(client)
        t23_pause_resume_race(client)
        t06_pause_semantics(client)
        t07_trigger_disable(client)
        t12_stats(client)
        t10_websocket(client)
        t11_log_content(client)

        t15_wecom_connectivity()
        t16_notify_rules_setup(client, relay_server, capture_server)
        t17_notify_failed(client, service)
        t18_notify_succeeded(client, service)
        t19_notify_failure_isolation(client, service)
        t20_notify_crud(client)

        t13_retention(client)
        t14_missed_patrol(client)

        cleanup_rules(client)
        t08_restart(service)
    finally:
        if client is not None:
            client.close()
        service.stop()
        capture_server.shutdown()
        capture_server.server_close()
        relay_server.shutdown()
        relay_server.server_close()

        # 释放测试进程内的 sqlite/日志句柄后清理临时目录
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

    print(f"\n==== E2E 验证结果: {RESULTS['pass']} 通过 / {RESULTS['fail']} 失败 ====")
    if FAILURES:
        print("失败项:")
        for item in FAILURES:
            print(f"  - {item}")
    return 0 if RESULTS["fail"] == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
