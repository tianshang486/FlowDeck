"""FlowDeck 后端核心验证脚本（调度核心 + 通知引擎 + 顶层兼容导出）。

运行方式（Windows，使用 FlowDeck 自带 venv）：
    d:\\py\\FlowDeck\\.venv\\Scripts\\python.exe scripts\\verify_backend.py

覆盖验证项：
1. import flowdeck；@task 定义 async/sync 任务各一 + register_pipeline 注册 + 重复注册幂等
2. orchestrator.start() 后定时触发 → run=SUCCEEDED、日志时间戳带 +08:00、输出数据文件可读
3. pause_pipeline → 下一次触发 run=SKIPPED；resume 后恢复
4. pydantic params pipeline：run_pipeline_now 传参成功 + 非法参数抛 ValueError（且不落库）
5. timeout_seconds=0.2 的 sleep 任务 → run FAILED + timeout 事件
6. 本地线程 http.server 捕获 webhook POST：failed 事件 payload
7. 手动触发 reason=api 与定时 reason=scheduled 可区分
附：run_missed_patrol 冒烟（延迟 import 无环）、list_rules 合并、get_next_run_times。

使用独立的临时数据库与存储目录，不污染项目目录。
"""

import asyncio
import json
import logging
import os
import sys
import tempfile
import threading
import time
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

# ---- hermetic 环境（必须在 import flowdeck 之前设置）----
_TMP = Path(tempfile.mkdtemp(prefix="flowdeck_verify_"))
os.environ["FLOWDECK_DATABASE_URL"] = "sqlite:///" + (_TMP / "verify.db").as_posix()
os.environ["FLOWDECK_STORAGE_DIR"] = str(_TMP / "storage")

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

import flowdeck  # noqa: E402
from apscheduler.triggers.cron import CronTrigger  # noqa: E402
from pydantic import BaseModel  # noqa: E402

from flowdeck import (  # noqa: E402
    Pipeline,
    Trigger,
    notification_manager,
    orchestrator,
    register_pipeline,
    task,
)
from flowdeck.database import repository  # noqa: E402
from flowdeck.notifications.engine import run_missed_patrol  # noqa: E402
from flowdeck.storage import get_logs_filename, read_task_data  # noqa: E402

logging.getLogger("apscheduler").setLevel(logging.WARNING)

_RESULTS = []


def check(name, cond, detail=""):
    passed = bool(cond)
    _RESULTS.append((passed, name, detail))
    print(("[PASS] " if passed else "[FAIL] ") + name + (f" | {detail}" if detail else ""))
    return passed


class _HookHandler(BaseHTTPRequestHandler):
    """捕获 webhook POST body 供断言。"""

    received = []

    def do_POST(self):
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length)
        try:
            _HookHandler.received.append(json.loads(body.decode("utf-8")))
        except Exception:
            _HookHandler.received.append({"_raw": body.decode("utf-8", "replace")})
        self.send_response(200)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def log_message(self, *args):
        pass


async def wait_until(predicate, timeout, desc, poll=0.25):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        value = predicate()
        if value:
            return value
        await asyncio.sleep(poll)
    raise AssertionError(f"timeout ({timeout}s) waiting for: {desc}")


def find_run(pipeline_id, match, page_size=30):
    runs, _ = repository.list_runs(pipeline_id=pipeline_id, page=1, page_size=page_size)
    for run in runs:  # id 降序
        if match(run):
            return run
    return None


def find_payload(**fields):
    for payload in _HookHandler.received:
        if all(payload.get(k) == v for k, v in fields.items()):
            return payload
    return None


async def main():
    check(
        "1. import flowdeck 成功，__version__ 语义版本号",
        isinstance(flowdeck.__version__, str) and flowdeck.__version__.count(".") == 2,
        f"version={flowdeck.__version__}",
    )

    repository.init_db()

    # 本地 webhook 服务器（线程化 http.server）
    server = ThreadingHTTPServer(("127.0.0.1", 0), _HookHandler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    hook_url = f"http://127.0.0.1:{server.server_address[1]}/hook"

    # DB 建 failed+timeout 规则 → json 模板投递到本地 webhook
    repository.create_rule(
        {
            "name": "verify-webhook",
            "events": ["failed", "timeout"],
            "pipeline_pattern": "",
            "webhook_url": hook_url,
            "template": "json",
            "enabled": True,
        }
    )

    # ---- 1) 任务定义 + 注册（幂等） ----
    @task
    async def async_hello():
        return {"kind": "async", "ok": True}

    @task
    def sync_hello():
        return {"kind": "sync", "ok": True}

    register_pipeline(
        id="verify_cron",
        tasks=[async_hello, sync_hello],
        triggers=[Trigger(id="every2s", schedule=CronTrigger(second="*/2"))],
    )
    register_pipeline(  # 重复注册：应 print 后直接返回
        id="verify_cron",
        tasks=[async_hello],
        triggers=[Trigger(id="dup", schedule=CronTrigger(second="*/2"))],
    )
    check(
        "1. 重复注册幂等（pipelines 唯一）",
        len(orchestrator.pipelines) == 1 and "verify_cron" in orchestrator.pipelines,
    )

    # ---- 2) start + 定时触发 ----
    orchestrator.start()
    await asyncio.sleep(0.5)
    jobs = orchestrator.scheduler.get_jobs()
    job_ids = [j.id for j in jobs]
    check(
        "2. start 注册 1 个 pipeline job + 2 个系统 job",
        [i for i in job_ids if i.startswith("verify_")] == ["verify_cron__every2s"]
        and "__flowdeck_retention" in job_ids
        and "__flowdeck_missed_patrol" in job_ids,
        str(job_ids),
    )

    run = await wait_until(
        lambda: find_run("verify_cron", lambda r: r.status == "succeeded"),
        15,
        "定时触发 SUCCEEDED",
    )
    check(
        "2. 定时 run=SUCCEEDED 且 reason=scheduled",
        run.status == "succeeded" and run.reason == "scheduled",
        f"run_id={run.id} reason={run.reason}",
    )
    check("2. run.trigger_id == every2s", run.trigger_id == "every2s")

    task_runs = repository.get_task_runs(run.id)
    check(
        "2. 两个 task_run 均成功",
        len(task_runs) == 2 and all(t.status == "succeeded" for t in task_runs),
    )

    log_file = get_logs_filename(run.id)
    log_text = log_file.read_text(encoding="utf-8") if log_file.is_file() else ""
    check("2. 日志文件存在且时间戳带 +08:00", "+08:00" in log_text, log_file.name)

    check(
        "2. async 任务输出数据文件可读",
        read_task_data(run.id, "async_hello") == {"kind": "async", "ok": True},
    )
    check(
        "2. sync 任务输出数据文件可读",
        read_task_data(run.id, "sync_hello") == {"kind": "sync", "ok": True},
    )

    nxt = orchestrator.get_next_run_times("verify_cron", "every2s", count=3)
    now_aware = datetime.now().astimezone()
    check(
        "2. get_next_run_times 返回 3 个未来时间",
        len(nxt) == 3 and all(t > now_aware for t in nxt),
    )

    # ---- 3) 暂停 / 恢复 ----
    orchestrator.pause_pipeline("verify_cron")
    skipped = await wait_until(
        lambda: find_run("verify_cron", lambda r: r.status == "skipped"),
        8,
        "暂停后 SKIPPED run",
    )
    check(
        "3. 暂停后下一次触发 run=SKIPPED + error 注明",
        "paused" in (skipped.error or ""),
        f"run_id={skipped.id} error={skipped.error}",
    )
    skipped_log = get_logs_filename(skipped.id)
    skipped_text = skipped_log.read_text(encoding="utf-8") if skipped_log.is_file() else ""
    check(
        "3. SKIPPED run 写日志行 run skipped: pipeline paused by UI",
        "run skipped: pipeline paused by UI" in skipped_text,
    )

    orchestrator.resume_pipeline("verify_cron")
    resumed = await wait_until(
        lambda: find_run(
            "verify_cron", lambda r: r.status == "succeeded" and r.id > skipped.id
        ),
        12,
        "resume 后 SUCCEEDED",
    )
    check("3. resume 后恢复执行（run=SUCCEEDED）", resumed.status == "succeeded",
          f"run_id={resumed.id}")

    # ---- 3b) 定时暂停（resume_at）：到期前 SKIPPED，到期自动恢复 ----
    from datetime import timedelta

    orchestrator.pause_pipeline("verify_cron", resume_at=datetime.now() + timedelta(seconds=6))
    override = repository.get_pipeline_override("verify_cron")
    check("3b. pause(resume_at) 落库且恢复时间正确",
          override is not None and override.resume_at is not None
          and (override.resume_at - datetime.now()).total_seconds() <= 6,
          f"resume_at={override.resume_at if override else None}")

    timed_skip = await wait_until(
        lambda: find_run(
            "verify_cron",
            lambda r: r.status == "skipped" and r.id > resumed.id
            and "until" in (r.error or ""),
        ),
        12,
        "到期前 SKIPPED（error 含 until）",
    )
    check("3b. 到期前触发 SKIPPED 且注明暂停至", "until" in (timed_skip.error or ""),
          f"run_id={timed_skip.id} error={timed_skip.error}")

    auto_resumed = await wait_until(
        lambda: find_run(
            "verify_cron", lambda r: r.status == "succeeded" and r.id > timed_skip.id
        ),
        15,
        "到期自动恢复 SUCCEEDED",
    )
    check("3b. resume_at 到期自动恢复执行（run=SUCCEEDED）",
          auto_resumed.status == "succeeded", f"run_id={auto_resumed.id}")
    check("3b. 自动恢复后 override 已清除",
          repository.get_pipeline_override("verify_cron") is None)

    # ---- 4) pydantic params ----
    class VerifyParams(BaseModel):
        value: int

    @task
    async def params_echo(params: VerifyParams):
        return {"value": params.value}

    register_pipeline(id="verify_params", tasks=[params_echo], params=VerifyParams)
    p_params = orchestrator.get_pipeline("verify_params")

    manual = orchestrator.run_pipeline_now(p_params, params={"value": 123})
    check(
        "4. 手动 run：PENDING + reason=api + trigger=_manual",
        manual.status == "pending" and manual.reason == "api" and manual.trigger_id == "_manual",
        f"run_id={manual.id}",
    )
    done = await wait_until(
        lambda: find_run(
            "verify_params", lambda r: r.id == manual.id and r.status == "succeeded"
        ),
        10,
        "params 手动运行成功",
    )
    check("4. params 传参成功且输出正确",
          read_task_data(done.id, "params_echo") == {"value": 123})

    before = len(repository.list_runs(pipeline_id="verify_params", page=1, page_size=50)[0])
    try:
        orchestrator.run_pipeline_now(p_params, params={"bad": 1})
        check("4. 非法参数抛 ValueError", False, "未抛出异常")
    except ValueError as exc:
        after = len(repository.list_runs(pipeline_id="verify_params", page=1, page_size=50)[0])
        check("4. 非法参数抛 ValueError 且未落库", before == after, str(exc)[:120])

    # 手动触发不检查暂停状态
    orchestrator.pause_pipeline("verify_params")
    manual2 = orchestrator.run_pipeline_now(p_params, params={"value": 7})
    done2 = await wait_until(
        lambda: find_run(
            "verify_params", lambda r: r.id == manual2.id and r.status == "succeeded"
        ),
        10,
        "暂停时手动运行仍执行",
    )
    orchestrator.resume_pipeline("verify_params")
    check("4. 手动触发不检查暂停状态", done2.status == "succeeded",
          f"run_id={done2.id}")

    # ---- 5) 超时 ----
    @task
    async def slow_task():
        await asyncio.sleep(2)

    p_timeout = Pipeline(id="verify_timeout", tasks=[slow_task], timeout_seconds=0.2)
    orchestrator.register_pipeline(p_timeout)
    t_run = orchestrator.run_pipeline_now(p_timeout)
    t_done = await wait_until(
        lambda: find_run(
            "verify_timeout", lambda r: r.id == t_run.id and r.status == "failed"
        ),
        10,
        "timeout run FAILED",
    )
    check(
        "5. 超时 run FAILED + error 注明 timeout",
        "timed out after 0.2s" in (t_done.error or ""),
        f"error={t_done.error}",
    )
    t_tasks = repository.get_task_runs(t_run.id)
    check(
        "5. 被超时打断的 task 标记 FAILED",
        len(t_tasks) == 1 and t_tasks[0].status == "failed",
    )
    timeout_payload = await wait_until(
        lambda: find_payload(event="timeout", pipeline_id="verify_timeout"),
        10,
        "timeout 事件 webhook payload",
    )
    check(
        "5. timeout 事件送达 webhook",
        timeout_payload is not None and timeout_payload.get("run_id") == t_run.id,
        json.dumps(timeout_payload, ensure_ascii=False)[:160] if timeout_payload else "",
    )

    # ---- 6) 失败事件 webhook ----
    @task
    async def boom_task():
        raise RuntimeError("boom-for-verify")

    p_fail = Pipeline(id="verify_fail", tasks=[boom_task])
    orchestrator.register_pipeline(p_fail)
    f_run = orchestrator.run_pipeline_now(p_fail)
    f_done = await wait_until(
        lambda: find_run(
            "verify_fail", lambda r: r.id == f_run.id and r.status == "failed"
        ),
        10,
        "failed run",
    )
    check("6. 失败 run error 含任务 traceback", "boom-for-verify" in (f_done.error or ""))
    failed_payload = await wait_until(
        lambda: find_payload(event="failed", pipeline_id="verify_fail"),
        10,
        "failed 事件 webhook payload",
    )
    check(
        "6. failed 事件 payload 含 run_id/status/error（error 模板截 200 字）",
        failed_payload is not None
        and failed_payload.get("run_id") == f_run.id
        and failed_payload.get("status") == "failed"
        and str(failed_payload.get("error") or "").startswith("Traceback"),
        json.dumps(failed_payload, ensure_ascii=False)[:160] if failed_payload else "",
    )

    # ---- 7) reason 区分 ----
    check(
        "7. 定时 reason=scheduled 与手动 reason=api 可区分",
        run.reason == "scheduled" and f_done.reason == "api" and done.reason == "api",
    )

    # ---- 附：missed 巡检冒烟（验证 engine→orchestrator 延迟 import 无环）----
    await run_missed_patrol()
    check("附. run_missed_patrol 冒烟无异常", True)

    rules = notification_manager.list_rules()
    check(
        "附. list_rules 合并 DB 规则（source=ui）",
        any(
            r["name"] == "verify-webhook"
            and r["source"] == "ui"
            and "failed" in r["events"]
            for r in rules
        ),
    )

    orchestrator.stop()
    server.shutdown()

    failed = [r for r in _RESULTS if not r[0]]
    print()
    print(f"===== {len(_RESULTS) - len(failed)}/{len(_RESULTS)} checks passed =====")
    if _HookHandler.received:
        print("--- captured webhook payloads ---")
        for p in _HookHandler.received:
            print(json.dumps(p, ensure_ascii=False)[:300])
    if failed:
        for _, name, detail in failed:
            print(f"  FAILED: {name} | {detail}")
        sys.exit(1)


if __name__ == "__main__":
    asyncio.run(main())
