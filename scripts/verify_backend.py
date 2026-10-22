"""FlowDeck 后端核心验证脚本（调度核心 + 通知引擎 + 顶层兼容导出）。

运行方式（Windows，使用 FlowDeck 自带 venv）：
    d:\\py\\FlowDeck\\.venv\\Scripts\\python.exe scripts\\verify_backend.py

覆盖验证项：
1. import flowdeck；@task 定义 async/sync 任务各一 + register_pipeline 注册 + 重复注册幂等
2. orchestrator.start() 后定时触发 → run=SUCCEEDED、日志时间戳带 +08:00、输出数据文件可读
3. pause_pipeline → 下一次触发 run=SKIPPED；resume 后恢复
4. pydantic params pipeline：run_pipeline_now 传参成功 + 非法参数抛 ValueError（且不落库）
5. timeout_seconds=0.2 的 sleep 任务 → run FAILED + timeout 事件
5b. 任务级重试：默认 retries=0 不重试 / 显式重试至成功 / 重试耗尽记 FAILED
6. 本地线程 http.server 捕获 webhook POST：failed 事件 payload
7. 手动触发 reason=api 与定时 reason=scheduled 可区分
8. 时间变量引擎：data_date=T-1 / overrides / 未知变量报错；SQL 渲染器：
   存储过程脚本（XACT_ABORT + 参数字面量 + 引号转义）与 SQL 文本渲染
9. UI 任务：DB CRUD、build/apply/remove 动态注册（免重启）、启动加载跳过停用
10. 补数/回填 worker：逐日串行、reason=backfill、params 快照、不受暂停限制
11. 断点续跑：断点前 SKIPPED 复用上游输出、source_run_id 追溯、非法断点失败
附：run_missed_patrol 冒烟（延迟 import 无环）、list_rules 合并、get_next_run_times。
附2. missed 巡检误报修复：新 trigger 无历史 run 不报 / 窗口内有 run 不报（coalesce 兼容）。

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

    # ---- 5b) 任务级重试 ----
    flaky_calls = {"n": 0}

    @task(retries=2, retry_delay=0.1)
    async def flaky_task():
        flaky_calls["n"] += 1
        if flaky_calls["n"] < 3:
            raise RuntimeError("flaky-transient")
        return {"attempts": flaky_calls["n"]}

    p_retry = Pipeline(id="verify_retry", tasks=[flaky_task])
    orchestrator.register_pipeline(p_retry)
    r_run = orchestrator.run_pipeline_now(p_retry)
    r_done = await wait_until(
        lambda: find_run(
            "verify_retry", lambda r: r.id == r_run.id and r.status == "succeeded"
        ),
        10,
        "retry run SUCCEEDED",
    )
    check("5b. 前 2 次失败第 3 次成功：重试后 run=SUCCEEDED", r_done.status == "succeeded")
    check("5b. 重试次数正确（共执行 3 次）", flaky_calls["n"] == 3, f"calls={flaky_calls['n']}")
    check("5b. 成功后输出正常落盘", read_task_data(r_done.id, "flaky_task") == {"attempts": 3})
    retry_log = get_logs_filename(r_done.id)
    retry_text = retry_log.read_text(encoding="utf-8") if retry_log.is_file() else ""
    check(
        "5b. 重试过程写日志（attempt 1/3, retrying）",
        "attempt 1/3" in retry_text and "retrying" in retry_text,
    )

    default_calls = {"n": 0}

    @task
    async def default_retry_task():
        default_calls["n"] += 1
        raise RuntimeError("no-retry-by-default")

    p_retry_def = Pipeline(id="verify_retry_default", tasks=[default_retry_task])
    orchestrator.register_pipeline(p_retry_def)
    d_run = orchestrator.run_pipeline_now(p_retry_def)
    d_done = await wait_until(
        lambda: find_run(
            "verify_retry_default",
            lambda r: r.id == d_run.id and r.status == "failed",
        ),
        10,
        "default no-retry run FAILED",
    )
    check(
        "5b. 默认 retries=0：失败不重试（仅执行 1 次）",
        d_done.status == "failed" and default_calls["n"] == 1,
        f"calls={default_calls['n']}",
    )

    always_calls = {"n": 0}

    @task(retries=1, retry_delay=0.05)
    async def always_fail_task():
        always_calls["n"] += 1
        raise RuntimeError("always-fail")

    p_retry2 = Pipeline(id="verify_retry_fail", tasks=[always_fail_task])
    orchestrator.register_pipeline(p_retry2)
    rf_run = orchestrator.run_pipeline_now(p_retry2)
    rf_done = await wait_until(
        lambda: find_run(
            "verify_retry_fail", lambda r: r.id == rf_run.id and r.status == "failed"
        ),
        10,
        "retry exhausted run FAILED",
    )
    check(
        "5b. 重试耗尽 run=FAILED 且 error 为最后一次 traceback",
        "always-fail" in (rf_done.error or ""),
        f"error={(rf_done.error or '')[:120]}",
    )
    check("5b. 重试耗尽执行次数正确（共 2 次）", always_calls["n"] == 2, f"calls={always_calls['n']}")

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

    # ---- 8) 时间变量引擎 + SQL 渲染器 ----
    from typing import Optional  # noqa: F401  (供下方参数模型引用)

    from flowdeck.tasks.sql_executor import build_procedure_script, render_task_sql
    from flowdeck.tasks.timevars import build_time_vars, render_vars

    vars_now = datetime(2026, 10, 16, 8, 30, 0)
    vars_table = build_time_vars(now=vars_now)
    check(
        "8. build_time_vars：data_date=T-1 / today / now 格式正确",
        vars_table["data_date"] == "2026-10-15"
        and vars_table["today"] == "2026-10-16"
        and vars_table["now"] == "2026-10-16 08:30:00",
        str(vars_table),
    )
    check(
        "8. overrides 覆盖 data_date（补数语义）",
        build_time_vars({"data_date": "2026-01-01"}, now=vars_now)["data_date"]
        == "2026-01-01",
    )
    try:
        build_time_vars({"bizdate": "x"}, now=vars_now)
        check("8. build_time_vars 未知变量抛 ValueError", False, "未抛出")
    except ValueError as exc:
        check(
            "8. build_time_vars 未知变量抛 ValueError（列出可用变量）",
            "bizdate" in str(exc) and "data_date" in str(exc),
            str(exc)[:100],
        )

    check(
        "8. render_vars 替换 ${data_date}",
        render_vars("WHERE d = '${data_date}'", {"data_date": "2026-10-15"})
        == "WHERE d = '2026-10-15'",
    )
    try:
        render_vars("${nope}", {"data_date": "x"})
        check("8. render_vars 未知变量抛 ValueError", False, "未抛出")
    except ValueError:
        check("8. render_vars 未知变量抛 ValueError", True)

    proc_script = build_procedure_script(
        "dbo.usp_x", {"数据日期": "2026-10-15", "n": 3}
    )
    check(
        "8. 存储过程脚本：XACT_ABORT + 参数字面量 + 返回值捕获",
        "SET XACT_ABORT ON;" in proc_script
        and "EXEC @result = dbo.usp_x @数据日期 = N'2026-10-15', @n = 3;" in proc_script
        and "SELECT @result AS result;" in proc_script,
        proc_script,
    )
    check(
        "8. 参数引号转义（O'Brien → O''Brien）",
        "N'O''Brien'" in build_procedure_script("dbo.p", {"s": "O'Brien"}),
    )
    sp_script, sp_params = render_task_sql(
        "procedure", "dbo.usp_x", {"数据日期": "${data_date}"}, {"data_date": "2026-10-05"}
    )
    check(
        "8. procedure 渲染：参数值替换、过程名不动、返回渲染后参数",
        "@数据日期 = N'2026-10-05'" in sp_script
        and "dbo.usp_x" in sp_script
        and sp_params["数据日期"] == "2026-10-05",
        sp_script,
    )
    sql_script, _ = render_task_sql(
        "sql", "DELETE t WHERE d='${data_date}'", None, {"data_date": "2026-10-05"}
    )
    check("8. sql 脚本文本渲染", sql_script == "DELETE t WHERE d='2026-10-05'", sql_script)

    # ---- 8b) 声明式动态参数 + Python 脚本执行器 ----
    from flowdeck.tasks.paramdefs import (
        build_param_model,
        ensure_required,
        legacy_params_to_defs,
        param_defaults,
        param_names,
        parse_param_defs,
    )
    from flowdeck.tasks.python_executor import (
        check_script,
        execute_python_task,
        format_script_error,
        test_python_script,
    )

    declared_defs = parse_param_defs(json.dumps([
        {"name": "region", "default": "cn-east", "required": False, "description": "区域"},
        {"name": "biz", "default": None, "required": True, "description": "必填"},
    ]))
    d_defaults, d_names = param_defaults(declared_defs), param_names(declared_defs)

    # 三级取值优先级：运行传入 > 参数默认值 > 内置时间变量默认
    merged = build_time_vars(
        {"biz": "B1"}, now=vars_now, declared=d_defaults, declared_names=d_names
    )
    check(
        "8b. 三级优先级：参数默认值兜底 region + 内置 data_date 仍在",
        merged["region"] == "cn-east"
        and merged["biz"] == "B1"
        and merged["data_date"] == "2026-10-15",
        str(merged),
    )
    merged2 = build_time_vars(
        {"biz": "B1", "region": "cn-west"}, now=vars_now,
        declared=d_defaults, declared_names=d_names,
    )
    check("8b. 运行传入覆盖参数默认值", merged2["region"] == "cn-west", str(merged2))
    try:
        build_time_vars(
            {"biz": "B1", "nope": "x"}, now=vars_now,
            declared=d_defaults, declared_names=d_names,
        )
        check("8b. 未声明 override 仍被拒", False, "未抛出")
    except ValueError as exc:
        check("8b. 未声明 override 仍被拒（列出可用名）", "nope" in str(exc), str(exc)[:120])
    try:
        ensure_required(declared_defs, {"region": "cn-east"})
        check("8b. 必填参数缺位报错", False, "未抛出")
    except ValueError as exc:
        check("8b. 必填参数缺位报错（指明参数名）", "biz" in str(exc), str(exc)[:120])
    ensure_required(declared_defs, {"region": "cn-east", "biz": "B1"})
    check("8b. 必填参数齐备不报错", True)

    # 嵌套默认值：默认值/传入值里的 ${引用} 递归展开（记忆化 + 引用链查环）
    nested = build_time_vars(
        now=vars_now, declared={"my_date": "${data_date}"}, declared_names=["my_date"]
    )
    check(
        "8b. 嵌套默认值 ${data_date} 渲染为实际日期",
        nested["my_date"] == "2026-10-15",
        str(nested),
    )
    backfill = build_time_vars(
        {"data_date": "2026-10-01"},
        now=vars_now,
        declared={"my_date": "${data_date}"},
        declared_names=["my_date"],
    )
    check(
        "8b. 嵌套默认值跟随补数覆盖 data_date",
        backfill["my_date"] == "2026-10-01",
        str(backfill),
    )
    fwd = build_time_vars(
        now=vars_now,
        declared={"a": "${data_date}", "b": "pre-${a}", "c": "${b}-x"},
        declared_names=["a", "b", "c"],
    )
    rev = build_time_vars(
        now=vars_now,
        declared={"c": "${b}-x", "b": "pre-${a}", "a": "${data_date}"},
        declared_names=["a", "b", "c"],
    )
    check(
        "8b. 链式嵌套展开且与声明顺序无关",
        fwd["c"] == rev["c"] == "pre-2026-10-15-x",
        f"{fwd['c']} / {rev['c']}",
    )
    try:
        build_time_vars(now=vars_now, declared={"p": "${nope}"})
        check("8b. 嵌套引用未知名被拒", False, "未抛出")
    except ValueError as exc:
        check(
            "8b. 嵌套引用未知名被拒（带来源链）",
            "nope" in str(exc) and "p" in str(exc),
            str(exc)[:120],
        )
    try:
        build_time_vars(now=vars_now, declared={"x": "${y}", "y": "${x}"})
        check("8b. 循环嵌套引用被拒", False, "未抛出")
    except ValueError as exc:
        check("8b. 循环嵌套引用被拒（报完整链路）", "->" in str(exc), str(exc)[:120])
    try:
        build_time_vars(now=vars_now, declared={"a": "${a}"})
        check("8b. 自引用被拒", False, "未抛出")
    except ValueError as exc:
        check("8b. 自引用被拒", True, str(exc)[:120])
    passed_in = build_time_vars(
        {"my_date": "${data_date}"},
        now=vars_now,
        declared={"my_date": ""},
        declared_names=["my_date"],
    )
    check(
        "8b. 传入值里的嵌套引用同样展开（运行弹窗回传默认值场景）",
        passed_in["my_date"] == "2026-10-15",
        str(passed_in),
    )

    # defs 解析与旧平铺降级
    check("8b. parse_param_defs 正常解析", [d.name for d in declared_defs] == ["region", "biz"])
    for raw, label in [
        ("{not json}", "非法 JSON"),
        ('{"a": 1}', "非数组"),
        ('[{"name": "a"}, {"name": "a"}]', "重复参数名"),
        ('[{"name": "1bad"}]', "非法参数名"),
        ('[{"name": "a", "defualt": "x"}]', "未知字段（拼错）"),
    ]:
        try:
            parse_param_defs(raw)
            check(f"8b. parse_param_defs 拒绝{label}", False, "未抛出")
        except ValueError:
            check(f"8b. parse_param_defs 拒绝{label}", True)

    legacy_defs = legacy_params_to_defs({"p1": "v1", "数据日期": "v2"})
    check(
        "8b. 旧平铺参数降级为 defs（非法标识符跳过）",
        [d.name for d in legacy_defs] == ["p1"] and legacy_defs[0].default == "v1",
        str([(d.name, d.default) for d in legacy_defs]),
    )

    param_model = build_param_model("verify_param", declared_defs)
    fields = set(getattr(param_model, "model_fields", None) or param_model.__fields__)
    check(
        "8b. build_param_model 生成运行参数模型（自定义参数 + data_date）",
        {"region", "biz", "data_date"} <= fields,
        str(sorted(fields)),
    )

    # Python 脚本：语法预检 / 行号映射 / 执行契约
    try:
        check_script("x = 1\ny = (2\n", "verify")
        check("8b. check_script 语法错抛 ValueError", False, "未抛出")
    except ValueError as exc:
        check(
            "8b. check_script 语法错含行号与原文",
            "第 2 行" in str(exc) and "y = (2" in str(exc),
            str(exc)[:160],
        )
    try:
        check_script("   ", "verify")
        check("8b. check_script 空脚本抛 ValueError", False, "未抛出")
    except ValueError:
        check("8b. check_script 空脚本抛 ValueError", True)
    check_script("x = 1\n", "verify")
    check("8b. check_script 合法脚本不抛", True)

    try:
        exec(compile("a = 1\nb = a / 0\n", "<ui-task:verify>", "exec"), {})
    except Exception as exc:
        msg = format_script_error(exc, "a = 1\nb = a / 0\n", "verify")
        check(
            "8b. format_script_error 映射回脚本行号（第 2 行 + 原文）",
            "第 2 行" in msg and "ZeroDivisionError" in msg and "b = a / 0" in msg,
            msg[:160],
        )

    py_out = execute_python_task(
        "logger.info('hi ${who}')\nresult = {'n': 2, 'who': '${who}'}\n",
        {"who": "flowdeck"},
        "verify",
    )
    check(
        "8b. execute_python_task：params 注入 + result 落盘",
        py_out["result"] == {"n": 2, "who": "flowdeck"}
        and any("INFO hi flowdeck" in line for line in py_out["logs"]),
        str(py_out)[:200],
    )
    no_result = execute_python_task("x = 1\n", {}, "verify")
    check(
        "8b. 未设置 result → 不算失败，落 note 提示",
        no_result["result"] is None and "result" in no_result.get("note", ""),
        str(no_result)[:160],
    )
    failed = test_python_script("raise ValueError('boom')\n", {}, "verify")
    check(
        "8b. test_python_script 运行期异常 → ok:false + 第 1 行 + 类型",
        failed["ok"] is False
        and "第 1 行" in failed["error"] and "ValueError" in failed["error"],
        str(failed["error"])[:160],
    )
    timed = test_python_script("import time\ntime.sleep(3)\nresult = 1\n", {}, "verify", None, 0.5)
    check(
        "8b. test_python_script 超时 → ok:false 且早退（<1.5s）",
        timed["ok"] is False and "未结束" in timed["error"] and timed["elapsed_ms"] < 1500,
        str({k: timed.get(k) for k in ("ok", "elapsed_ms", "error")})[:160],
    )

    # ---- 9) UI 任务：CRUD + 动态注册/注销 + 启动加载 ----
    from flowdeck.config import settings
    from flowdeck.tasks.ui_registry import (
        apply_ui_pipeline,
        build_ui_pipeline,
        load_ui_pipelines,
        remove_ui_pipeline,
    )

    settings.datasources["verify_ds"] = "mssql://verify/fake"
    ui_row = repository.create_ui_pipeline(
        {
            "id": "ui_verify",
            "name": "UI 验证任务",
            "description": None,
            "task_type": "procedure",
            "sql_text": "dbo.usp_verify",
            "params_json": json.dumps({"数据日期": "${data_date}"}),
            "datasource": "verify_ds",
            "cron": "0 7 * * *\n30 12 * * *",
            "timeout_seconds": None,
            "retries": 0,
            "retry_delay": 0.0,
            "enabled": True,
        }
    )
    check(
        "9. create_ui_pipeline 落库",
        repository.get_ui_pipeline("ui_verify") is not None,
    )

    ui_pipeline = build_ui_pipeline(ui_row)
    check(
        "9. build_ui_pipeline：id / params 模型 / 双 cron 触发器",
        ui_pipeline.id == "ui_verify"
        and ui_pipeline.params is not None
        and [t.id for t in ui_pipeline.triggers]
        == ["ui_verify_trigger_1", "ui_verify_trigger_2"],
        str([t.id for t in ui_pipeline.triggers]),
    )

    try:
        bad_row = repository.create_ui_pipeline(
            {
                "id": "ui_verify_bad",
                "name": "坏数据源",
                "task_type": "sql",
                "sql_text": "SELECT 1",
                "datasource": "verify_ds_missing",
                "cron": None,
                "retries": 0,
                "retry_delay": 0.0,
                "enabled": True,
            }
        )
        build_ui_pipeline(bad_row)
        check("9. 未知数据源抛 ValueError", False, "未抛出")
    except ValueError:
        check("9. 未知数据源抛 ValueError", True)
    finally:
        repository.delete_ui_pipeline("ui_verify_bad")

    applied = apply_ui_pipeline(ui_row)
    check(
        "9. apply_ui_pipeline 注册进调度器（免重启）",
        orchestrator.pipelines.get("ui_verify") is applied
        and any(
            j.id == "ui_verify__ui_verify_trigger_1"
            for j in orchestrator.scheduler.get_jobs()
        ),
        str([j.id for j in orchestrator.scheduler.get_jobs() if j.id.startswith("ui_verify")]),
    )
    check(
        "9. remove_ui_pipeline 注销且幂等",
        remove_ui_pipeline("ui_verify")
        and "ui_verify" not in orchestrator.pipelines
        and remove_ui_pipeline("ui_verify") is False,
    )

    repository.update_ui_pipeline("ui_verify", {"name": "改名任务"})
    check(
        "9. update_ui_pipeline 生效",
        repository.get_ui_pipeline("ui_verify").name == "改名任务",
    )

    repository.create_ui_pipeline(
        {
            "id": "ui_verify_off",
            "name": "停用任务",
            "task_type": "sql",
            "sql_text": "SELECT 1",
            "datasource": "verify_ds",
            "cron": None,
            "retries": 0,
            "retry_delay": 0.0,
            "enabled": False,
        }
    )
    loaded = load_ui_pipelines()
    check(
        "9. 启动加载：启用任务注册、停用任务跳过",
        "ui_verify" in orchestrator.pipelines
        and "ui_verify_off" not in orchestrator.pipelines
        and loaded >= 1,
        f"loaded={loaded}",
    )

    # ---- 10) 补数/回填：逐日串行 + reason=backfill + 不受暂停限制 ----
    from flowdeck.orchestrator.executor import MANUAL_TRIGGER_ID
    from flowdeck.tasks.ui_registry import _backfill_worker

    backfill_seen = []

    class BackfillParams(BaseModel):
        data_date: Optional[str] = None

    @task
    async def backfill_probe(params: BackfillParams):
        backfill_seen.append(params.data_date)
        return {"data_date": params.data_date}

    p_backfill = Pipeline(
        id="verify_backfill", tasks=[backfill_probe], params=BackfillParams
    )
    orchestrator.register_pipeline(p_backfill)

    await _backfill_worker(
        p_backfill, [datetime(2026, 10, 1), datetime(2026, 10, 2)]
    )
    check(
        "10. 补数按日期升序逐日执行",
        backfill_seen == ["2026-10-01", "2026-10-02"],
        str(backfill_seen),
    )
    bf_runs, bf_total = repository.list_runs(
        pipeline_id="verify_backfill", page=1, page_size=10
    )
    check(
        "10. backfill run：trigger=_manual / reason=backfill / params 快照",
        bf_total == 2
        and all(r.reason == "backfill" and r.trigger_id == MANUAL_TRIGGER_ID for r in bf_runs)
        and all(
            json.loads(r.input_params).get("data_date") in ("2026-10-01", "2026-10-02")
            for r in bf_runs
        ),
        str([(r.reason, r.trigger_id, r.input_params) for r in bf_runs]),
    )

    orchestrator.pause_pipeline("verify_backfill")
    await _backfill_worker(p_backfill, [datetime(2026, 10, 3)])
    orchestrator.resume_pipeline("verify_backfill")
    _, bf_total2 = repository.list_runs(
        pipeline_id="verify_backfill", page=1, page_size=10
    )
    check(
        "10. 暂停期间手动补数仍执行（与立即运行同语义）",
        bf_total2 == 3 and backfill_seen[-1] == "2026-10-03",
        f"total={bf_total2} seen={backfill_seen}",
    )

    # ---- 11) 断点续跑：SKIPPED 复用上游输出 + source_run_id 追溯 ----
    call_state = {"t2": 0}

    @task
    async def resume_t1():
        return {"v": 1}

    @task
    async def resume_t2():
        call_state["t2"] += 1
        if call_state["t2"] == 1:
            raise RuntimeError("t2-first-fail")
        return {"v": 2}

    @task
    async def resume_t3():
        return {"done": True}

    p_resume = Pipeline(id="verify_resume", tasks=[resume_t1, resume_t2, resume_t3])
    orchestrator.register_pipeline(p_resume)

    src_run = orchestrator.run_pipeline_now(p_resume)
    src_done = await wait_until(
        lambda: find_run(
            "verify_resume",
            lambda r: r.id == src_run.id and r.status in ("failed", "succeeded"),
        ),
        10,
        "续跑源 run 结束",
    )
    check(
        "11. 首次运行 t2 失败 → run FAILED",
        src_done.status == "failed" and "t2-first-fail" in (src_done.error or ""),
    )
    src_tasks = repository.get_task_runs(src_run.id)
    check(
        "11. 失败 run 任务记录：t1 成功、t2 失败、t3 未执行",
        [t.status for t in src_tasks] == ["succeeded", "failed"],
        str([(t.task_id, t.status) for t in src_tasks]),
    )

    resumed_run = orchestrator.run_pipeline_now(
        p_resume, source_run_id=src_run.id, resume_from="resume_t2"
    )
    resumed_done = await wait_until(
        lambda: find_run(
            "verify_resume",
            lambda r: r.id == resumed_run.id and r.status in ("failed", "succeeded"),
        ),
        10,
        "续跑 run 结束",
    )
    check("11. 断点续跑 run SUCCEEDED", resumed_done.status == "succeeded")
    check(
        "11. source_run_id 记录来源 run",
        resumed_done.source_run_id == src_run.id,
        f"source_run_id={resumed_done.source_run_id}",
    )
    resumed_tasks = repository.get_task_runs(resumed_run.id)
    check(
        "11. 续跑任务序列：t1 SKIPPED → t2/t3 SUCCEEDED",
        [t.status for t in resumed_tasks] == ["skipped", "succeeded", "succeeded"],
        str([(t.task_id, t.status) for t in resumed_tasks]),
    )
    check(
        "11. 续跑时 t2 只真实执行一次（累计 2 次调用）",
        call_state["t2"] == 2,
        f"calls={call_state['t2']}",
    )
    check(
        "11. 续跑下游任务正常落盘",
        read_task_data(resumed_run.id, "resume_t3") == {"done": True},
    )

    ghost_run = orchestrator.run_pipeline_now(
        p_resume, source_run_id=src_run.id, resume_from="ghost"
    )
    ghost_done = await wait_until(
        lambda: find_run(
            "verify_resume",
            lambda r: r.id == ghost_run.id and r.status in ("failed", "succeeded"),
        ),
        10,
        "非法断点 run 结束",
    )
    check(
        "11. resume_from 不在任务列表 → run FAILED（cannot resume）",
        ghost_done.status == "failed" and "cannot resume" in (ghost_done.error or ""),
        f"error={(ghost_done.error or '')[:120]}",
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

    # ---- 附2: missed 巡检误报修复验证 ----
    class _MissedCapture(logging.Handler):
        records = []

        def emit(self, record):
            msg = record.getMessage()
            if "Missed runs" in msg:
                _MissedCapture.records.append(msg)

    capture = _MissedCapture()
    patrol_logger = logging.getLogger("flowdeck.notifications.engine")
    patrol_logger.addHandler(capture)

    @task
    async def never_ran_task():
        return {"ok": True}

    register_pipeline(
        id="verify_never_ran",
        tasks=[never_ran_task],
        triggers=[Trigger(id="never", schedule=CronTrigger(second="*/2"))],
    )
    check(
        "附2. 新注册 trigger 无历史 run",
        repository.first_run_time("verify_never_ran", "never") is None,
    )
    await run_missed_patrol()
    check(
        "附2. 无历史 run 的新 trigger 不误报 missed",
        not any("verify_never_ran" in m for m in _MissedCapture.records),
        str(_MissedCapture.records)[:160],
    )
    await run_missed_patrol()
    check(
        "附2. 窗口内有 run 的 trigger 不误报 missed（coalesce 兼容）",
        not any("verify_cron" in m for m in _MissedCapture.records),
        str(_MissedCapture.records)[:160],
    )
    patrol_logger.removeHandler(capture)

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
