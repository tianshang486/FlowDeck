"""FlowDeck demo 应用（example/demo_app.py）后端全链路验证脚本。

用法：d:/py/FlowDeck/.venv/Scripts/python.exe scripts/verify_demo.py

以子进程启动 demo 应用（端口 8655），通过 httpx 对真实 HTTP 服务做全链路验证：
pipeline 注册 / 定时触发 / 日志时区 / 任务输出 / 参数校验 / ETL 数据流 /
失败与超时 / 通知 webhook 投递 / dashboard / stats / 暂停恢复语义。

测试数据（数据库 + 文件产物）全部落在临时目录（FLOWDECK_DATABASE_URL /
FLOWDECK_STORAGE_DIR 指向 tempfile.mkdtemp），不污染项目根的 data/ 与
.flowdeck/；结束后保留临时目录供排查。
"""

import json
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
from datetime import date
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parent.parent
TMP = Path(tempfile.mkdtemp(prefix="flowdeck_verify_demo_"))
BASE_URL = "http://127.0.0.1:8655"
DEMO_PIPELINES = {
    "demo_heartbeat",
    "demo_report",
    "demo_etl",
    "demo_flaky",
    "demo_timeout",
}

# 环境隔离：子进程（demo_app）的数据库与文件产物全部指向临时目录。
# 注意 sqlite URL 用绝对路径，避免相对路径以 CWD（FlowDeck 根）解析。
os.environ["FLOWDECK_DATABASE_URL"] = f"sqlite:///{(TMP / 'demo.db').as_posix()}"
os.environ["FLOWDECK_STORAGE_DIR"] = str(TMP / "storage")

RESULTS = {"pass": 0, "fail": 0}
FAILURES = []

CAPTURED = []  # 本地捕获服务器收到的通知 payload


def check(name: str, cond, detail: str = "") -> None:
    if cond:
        RESULTS["pass"] += 1
        print(f"  [PASS] {name}")
    else:
        RESULTS["fail"] += 1
        FAILURES.append(f"{name} {detail}")
        print(f"  [FAIL] {name}  {detail}")


# ---------------------------------------------------------------------------
# 本地 webhook 捕获服务器
# ---------------------------------------------------------------------------


class _CaptureHandler(BaseHTTPRequestHandler):
    def do_POST(self):  # noqa: N802
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length)
        try:
            CAPTURED.append(json.loads(body))
        except Exception:
            CAPTURED.append({"_raw": body.decode("utf-8", "replace")})
        self.send_response(200)
        self.end_headers()

    def log_message(self, *args):  # 静默访问日志
        pass


def start_capture_server() -> ThreadingHTTPServer:
    server = ThreadingHTTPServer(("127.0.0.1", 0), _CaptureHandler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


# ---------------------------------------------------------------------------
# demo 应用子进程
# ---------------------------------------------------------------------------


def start_demo_app() -> subprocess.Popen:
    """子进程启动 example/demo_app.py（端口 8655），等待 /api/health 就绪。"""
    proc = subprocess.Popen(
        [sys.executable, "example/demo_app.py"],
        cwd=str(ROOT),
        env=os.environ.copy(),
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )

    deadline = time.time() + 30
    while time.time() < deadline:
        if proc.poll() is not None:
            raise RuntimeError(f"demo 应用进程提前退出，code={proc.returncode}")
        try:
            if httpx.get(f"{BASE_URL}/api/health", timeout=2).status_code == 200:
                return proc
        except httpx.HTTPError:
            pass
        time.sleep(0.3)

    proc.kill()
    raise RuntimeError("demo 应用 30s 内未就绪（/api/health 不可达）")


# ---------------------------------------------------------------------------
# 工具
# ---------------------------------------------------------------------------


def run_pipeline(client: httpx.Client, pipeline_id: str, params=None):
    body = {"params": params} if params is not None else {}
    return client.post(f"/api/pipelines/{pipeline_id}/run", json=body)


def wait_status(client: httpx.Client, run_id, statuses, timeout=30) -> dict:
    deadline = time.time() + timeout
    run = {}
    while time.time() < deadline:
        run = client.get(f"/api/runs/{run_id}").json()
        if run.get("status") in statuses:
            break
        time.sleep(0.3)
    return run


def trigger_until_failed(client: httpx.Client, pipeline_id: str, attempts=10):
    """循环手动触发直至出现一次 FAILED run（用于 demo_flaky）。"""
    for _ in range(attempts):
        r = run_pipeline(client, pipeline_id)
        if r.status_code != 200:
            return None
        run = wait_status(client, r.json()["run_id"], {"succeeded", "failed"})
        if run.get("status") == "failed":
            return run
    return None


def list_heartbeat_runs(client: httpx.Client) -> list:
    return client.get(
        "/api/runs", params={"pipeline_id": "demo_heartbeat", "page_size": 200}
    ).json()["items"]


# ---------------------------------------------------------------------------
# 验证项
# ---------------------------------------------------------------------------


def t1_pipelines_list(client):
    print("== 1. GET /api/pipelines：5 个 demo pipeline 注册 ==")
    r = client.get("/api/pipelines")
    check("GET /api/pipelines 200", r.status_code == 200, f"got {r.status_code}")
    items = r.json().get("pipelines", [])
    ids = {p.get("id") for p in items}
    check("5 个 demo pipeline 全部出现", DEMO_PIPELINES <= ids, str(ids))

    by_id = {p["id"]: p for p in items}
    hb = by_id.get("demo_heartbeat", {})
    hb_trigger = (hb.get("triggers") or [{}])[0]
    check(
        "demo_heartbeat 的 trigger next_run_time 非空",
        hb_trigger.get("next_run_time") is not None,
        str(hb_trigger),
    )
    check(
        "demo_report 的 trigger next_run_time 非空",
        ((by_id.get("demo_report", {}).get("triggers") or [{}])[0]).get(
            "next_run_time"
        )
        is not None,
    )
    check(
        "demo_etl timeout_seconds=30（注册后赋值生效）",
        by_id.get("demo_etl", {}).get("timeout_seconds") == 30,
        str(by_id.get("demo_etl", {}).get("timeout_seconds")),
    )
    check(
        "demo_timeout timeout_seconds=1",
        by_id.get("demo_timeout", {}).get("timeout_seconds") == 1,
        str(by_id.get("demo_timeout", {}).get("timeout_seconds")),
    )
    check(
        "纯手动 pipeline 无触发器",
        (by_id.get("demo_flaky", {}).get("triggers") or []) == []
        and by_id.get("demo_flaky", {}).get("next_run_time") is None,
    )


def t2_heartbeat_scheduled(client):
    print("== 2. demo_heartbeat 定时触发（等待 <=70s） ==")
    scheduled = None
    deadline = time.time() + 70
    while time.time() < deadline:
        items = client.get(
            "/api/runs", params={"pipeline_id": "demo_heartbeat", "page_size": 50}
        ).json()["items"]
        scheduled = next(
            (
                r
                for r in items
                if r["status"] == "succeeded" and r["reason"] == "scheduled"
            ),
            None,
        )
        if scheduled is not None:
            break
        time.sleep(2)

    check("<=70s 出现定时触发的 SUCCEEDED run", scheduled is not None)
    if scheduled is None:
        return

    run_id = scheduled["id"]
    r_logs = client.get(f"/api/runs/{run_id}/logs")
    check(
        "定时 run 日志非空",
        r_logs.status_code == 200 and bool(r_logs.text.strip()),
        f"got {r_logs.status_code}",
    )
    timestamps = []
    for line in r_logs.text.splitlines():
        if not line.strip():
            continue
        try:
            timestamps.append(json.loads(line).get("timestamp", ""))
        except ValueError:
            pass
    check(
        "日志时间戳含 +08:00（本地时区）",
        bool(timestamps) and all(t.endswith("+08:00") for t in timestamps),
        str(timestamps[:2]),
    )

    r_data = client.get(f"/api/runs/{run_id}/data/demo_heartbeat")
    check(
        "GET /api/runs/{id}/data/demo_heartbeat 返回 JSON",
        r_data.status_code == 200
        and isinstance(r_data.json(), dict)
        and "value" in r_data.json()
        and "time" in r_data.json(),
        r_data.text[:120],
    )


def t3_report_params(client):
    print("== 3. demo_report 手动带参运行 / 非法参数 422 ==")
    r = run_pipeline(client, "demo_report", {"days": 14})
    check("POST run（days=14）200", r.status_code == 200, r.text[:120])
    run_id = r.json().get("run_id")
    run = wait_status(client, run_id, {"succeeded", "failed"})
    check(
        "days=14 运行 SUCCEEDED",
        run.get("status") == "succeeded",
        f"{run.get('status')} {(run.get('error') or '')[:120]}",
    )
    check(
        "input_params 回读为 {'days': 14}",
        run.get("input_params") == {"days": 14},
        str(run.get("input_params")),
    )
    data = client.get(f"/api/runs/{run_id}/data/demo_report")
    check(
        "报表输出含 days=14 与 14 行数据",
        data.status_code == 200
        and data.json().get("days") == 14
        and len(data.json().get("rows", [])) == 14,
        data.text[:120],
    )

    r_bad = run_pipeline(client, "demo_report", {"days": 999})
    check(
        "非法参数 days=999 -> 422",
        r_bad.status_code == 422,
        f"got {r_bad.status_code} {r_bad.text[:120]}",
    )


def t4_etl_chain(client):
    print("== 4. demo_etl 三任务链式运行 ==")
    r = run_pipeline(client, "demo_etl")
    check("POST demo_etl/run 200", r.status_code == 200, r.text[:120])
    run_id = r.json().get("run_id")
    run = wait_status(client, run_id, {"succeeded", "failed"})
    check(
        "demo_etl SUCCEEDED",
        run.get("status") == "succeeded",
        f"{run.get('status')} {(run.get('error') or '')[:120]}",
    )

    task_runs = run.get("task_runs", [])
    check("3 个 task_runs", len(task_runs) == 3, str(len(task_runs)))
    check(
        "task 顺序为 fetch -> transform -> load 且全部成功",
        [t.get("task_id") for t in task_runs]
        == ["demo_etl_fetch", "demo_etl_transform", "demo_etl_load"]
        and all(t.get("status") == "succeeded" for t in task_runs),
        str([(t.get("task_id"), t.get("status")) for t in task_runs]),
    )

    fetch_data = client.get(f"/api/runs/{run_id}/data/demo_etl_fetch")
    check(
        "fetch 输出为订单列表",
        fetch_data.status_code == 200
        and isinstance(fetch_data.json(), list)
        and bool(fetch_data.json())
        and "order_id" in fetch_data.json()[0],
        fetch_data.text[:120],
    )
    load_data = client.get(f"/api/runs/{run_id}/data/demo_etl_load")
    check(
        "load 输出含 fetch 链路产物（order_ids 一致）",
        load_data.status_code == 200
        and set(load_data.json().get("order_ids", []))
        == {row["order_id"] for row in fetch_data.json()}
        and load_data.json().get("loaded") == len(fetch_data.json()),
        load_data.text[:160],
    )


def t5_timeout(client):
    print("== 5. demo_timeout 超时中断 ==")
    r = run_pipeline(client, "demo_timeout")
    check("POST demo_timeout/run 200", r.status_code == 200, r.text[:120])
    run = wait_status(client, r.json().get("run_id"), {"succeeded", "failed"}, timeout=15)
    check("demo_timeout 运行 FAILED", run.get("status") == "failed", str(run.get("status")))
    check(
        "error 注明超时（timed out）",
        "timed out" in (run.get("error") or ""),
        (run.get("error") or "")[:120],
    )


def t6_flaky_failure(client):
    print("== 6. demo_flaky 循环触发至失败 ==")
    failed = trigger_until_failed(client, "demo_flaky")
    check("<=10 次触发出现一次 FAILED", failed is not None)
    check("FAILED run 的 error 字段非空", failed is not None and bool(failed.get("error")))


def t7_notifications(client, server):
    print("== 7. 通知规则 -> webhook 投递 ==")
    port = server.server_address[1]
    r = client.post(
        "/api/notifications",
        json={
            "name": "demo-verify-失败告警",
            "events": ["failed"],
            "pipeline_pattern": "",
            "webhook_url": f"http://127.0.0.1:{port}/hook",
            "template": "json",
        },
    )
    check("POST /api/notifications 建规则 200", r.status_code == 200, r.text[:160])
    rule_id = r.json().get("id") if r.status_code == 200 else None
    check("规则返回 int id 且 source=ui", isinstance(rule_id, int) and r.json().get("source") == "ui")

    CAPTURED.clear()
    failed = trigger_until_failed(client, "demo_flaky")
    check("通知测试：触发 demo_flaky 至失败", failed is not None)

    got = None
    deadline = time.time() + 10
    while time.time() < deadline:
        if CAPTURED:
            got = CAPTURED[0]
            break
        time.sleep(0.3)
    check("捕获服务器收到 webhook POST", got is not None, str(CAPTURED)[:160])
    check(
        "payload 含 pipeline_id=demo_flaky",
        got is not None and got.get("pipeline_id") == "demo_flaky",
        str(got)[:200],
    )
    check(
        "payload 含 run_id 与 error",
        got is not None
        and isinstance(got.get("run_id"), int)
        and bool(got.get("error")),
        str(got)[:200],
    )

    if rule_id is not None:
        r_del = client.delete(f"/api/notifications/{rule_id}")
        check("DELETE 测试通知规则 200", r_del.status_code == 200, r_del.text[:120])


def t8_dashboard(client):
    print("== 8. GET /api/dashboard/summary ==")
    r = client.get("/api/dashboard/summary")
    check("GET summary 200", r.status_code == 200, f"got {r.status_code}")
    data = r.json()
    check("today.total > 0", data.get("today", {}).get("total", 0) > 0, str(data.get("today")))
    check(
        "upcoming 含 demo_heartbeat",
        any(u.get("pipeline_id") == "demo_heartbeat" for u in data.get("upcoming", [])),
        str(data.get("upcoming"))[:200],
    )
    check(
        "recent_failed 含 demo_flaky/demo_timeout",
        any(
            u.get("pipeline_id") in ("demo_flaky", "demo_timeout")
            for u in data.get("recent_failed", [])
        ),
        str(data.get("recent_failed"))[:200],
    )


def t9_stats(client):
    print("== 9. GET /api/pipelines/demo_heartbeat/stats?days=7 ==")
    r = client.get("/api/pipelines/demo_heartbeat/stats", params={"days": 7})
    check("GET stats 200", r.status_code == 200, f"got {r.status_code}")
    daily = r.json().get("daily", [])
    today = date.today().isoformat()
    check(
        "daily 数组有当日聚合",
        any(d.get("date") == today and d.get("total", 0) >= 1 for d in daily),
        str(daily),
    )


def t10_pause_resume(client):
    print("== 10. 暂停语义：pause -> upcoming 排除 -> 70s 无新增非 SKIPPED -> resume ==")
    baseline = {r["id"] for r in list_heartbeat_runs(client)}

    r = client.post("/api/pipelines/demo_heartbeat/pause")
    check("pause 返回 paused=true", r.status_code == 200 and r.json() == {"paused": True, "resume_at": None}, r.text[:120])

    summary = client.get("/api/dashboard/summary").json()
    check(
        "暂停后 upcoming 不再包含 demo_heartbeat",
        all(u.get("pipeline_id") != "demo_heartbeat" for u in summary.get("upcoming", [])),
        str(summary.get("upcoming"))[:200],
    )
    item = next(
        (p for p in client.get("/api/pipelines").json()["pipelines"] if p["id"] == "demo_heartbeat"),
        {},
    )
    check(
        "暂停后 trigger / pipeline 的 next_run_time 均为 null",
        (item.get("triggers") or [{}])[0].get("next_run_time") is None
        and item.get("next_run_time") is None,
    )

    time.sleep(70)
    new_runs = [r for r in list_heartbeat_runs(client) if r["id"] not in baseline]
    check("暂停期间调度仍触发（产生 run 记录）", len(new_runs) >= 1, str([(r["id"], r["status"]) for r in new_runs]))
    check(
        "新增 run 全部为 SKIPPED（无非 SKIPPED 新增）",
        bool(new_runs) and all(r["status"] == "skipped" for r in new_runs),
        str([(r["id"], r["status"]) for r in new_runs]),
    )

    r = client.post("/api/pipelines/demo_heartbeat/resume")
    check("resume 返回 paused=false", r.status_code == 200 and r.json() == {"paused": False, "resume_at": None}, r.text[:120])
    item = next(
        (p for p in client.get("/api/pipelines").json()["pipelines"] if p["id"] == "demo_heartbeat"),
        {},
    )
    check(
        "恢复后 trigger next_run_time 恢复非空",
        (item.get("triggers") or [{}])[0].get("next_run_time") is not None,
    )


def t11_ui_http_python(client):
    print("== 11. UI 在线配置：HTTP / Python 任务真跑一次 ==")
    # HTTP：打自身 /api/health（无外部依赖），状态码 + json_checks 双重判定
    http_body = {
        "id": "demo_ui_http",
        "name": "HTTP 自检",
        "task_type": "http",
        "sql_text": "",
        "datasource": "",
        "request": {
            "version": 1,
            "method": "GET",
            "url": f"{BASE_URL}/api/health",
            "query": [],
            "headers": [],
            "auth": {"type": "none"},
            "body": {"mode": "none"},
            "options": {
                "timeout_seconds": 5,
                "verify_tls": True,
                "follow_redirects": True,
                "max_redirects": 5,
            },
            "verify": {
                "status_codes": "200-299",
                "json_checks": [
                    {"path": "$.status", "op": "equals", "value": "ok", "enabled": True}
                ],
            },
            "response": {
                "truncate_kb": 16,
                "capture_headers": ["Content-Type"],
                "store_body": "json",
            },
        },
        "enabled": True,
    }
    r = client.post("/api/ui-pipelines", json=http_body)
    check(
        "创建 HTTP 在线任务 200 且已注册",
        r.status_code == 200 and r.json().get("registered") is True,
        r.text[:200],
    )
    run_id = client.post("/api/pipelines/demo_ui_http/run", json={}).json().get("run_id")
    run = wait_status(client, run_id, {"succeeded", "failed"})
    out = client.get(f"/api/runs/{run_id}/data/demo_ui_http").json()
    check(
        "HTTP 在线任务运行成功 + 输出状态码/断言明细",
        run.get("status") == "succeeded"
        and out.get("status_code") == 200
        and (out.get("verify") or {}).get("passed") is True,
        str(out)[:200],
    )

    # Python：${data_date} 渲染 + result 落盘
    py_body = {
        "id": "demo_ui_py",
        "name": "Python 自检",
        "task_type": "python",
        "sql_text": (
            "logger.info('demo python task')\n"
            "result = {'sum': 1 + 2, 'd': '${data_date}'}\n"
        ),
        "datasource": "",
        "enabled": True,
    }
    r = client.post("/api/ui-pipelines", json=py_body)
    check(
        "创建 Python 在线任务 200 且已注册",
        r.status_code == 200 and r.json().get("registered") is True,
        r.text[:200],
    )
    run_id = client.post("/api/pipelines/demo_ui_py/run", json={}).json().get("run_id")
    run = wait_status(client, run_id, {"succeeded", "failed"})
    out = client.get(f"/api/runs/{run_id}/data/demo_ui_py").json()
    result = out.get("result") or {}
    check(
        "Python 在线任务运行成功 + result 落盘（变量已渲染）",
        run.get("status") == "succeeded"
        and result.get("sum") == 3
        and re.match(r"\d{4}-\d{2}-\d{2}", result.get("d", "")) is not None,
        str(out)[:200],
    )

    for pipeline_id in ("demo_ui_http", "demo_ui_py"):
        client.delete(f"/api/ui-pipelines/{pipeline_id}")
    check(
        "清理在线任务（列表已移除）",
        all(
            p.get("id") not in ("demo_ui_http", "demo_ui_py")
            for p in client.get("/api/pipelines").json()["pipelines"]
        ),
    )


def cleanup_notification_rules(client):
    print("== 清理测试期间产生的通知规则 ==")
    rules = client.get("/api/notifications").json().get("rules", [])
    ui_rules = [r for r in rules if r.get("source") == "ui"]
    for rule in ui_rules:
        client.delete(f"/api/notifications/{rule['id']}")
    remaining = client.get("/api/notifications").json().get("rules", [])
    check(
        "测试通知规则已全部清理",
        all(r.get("source") != "ui" for r in remaining),
        str(remaining)[:200],
    )


def main() -> int:
    print(f"临时数据目录（保留供排查）: {TMP}")
    print(f"隔离环境: FLOWDECK_DATABASE_URL={os.environ['FLOWDECK_DATABASE_URL']}")
    print(f"          FLOWDECK_STORAGE_DIR={os.environ['FLOWDECK_STORAGE_DIR']}")

    server = start_capture_server()
    proc = None
    client = httpx.Client(base_url=BASE_URL, timeout=15)
    try:
        print("\n== 0. 子进程启动 example/demo_app.py（端口 8655） ==")
        try:
            proc = start_demo_app()
            check("demo 应用 /api/health 就绪", True)
        except RuntimeError as exc:
            check("demo 应用 /api/health 就绪", False, str(exc))
            return 1

        t1_pipelines_list(client)
        t2_heartbeat_scheduled(client)
        t3_report_params(client)
        t4_etl_chain(client)
        t5_timeout(client)
        t6_flaky_failure(client)
        t7_notifications(client, server)
        t8_dashboard(client)
        t9_stats(client)
        t10_pause_resume(client)
        t11_ui_http_python(client)
        cleanup_notification_rules(client)
    finally:
        client.close()
        if proc is not None and proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                proc.kill()
        server.shutdown()
        server.server_close()

    print(f"\n临时数据目录（保留供排查）: {TMP}")
    print(f"==== 验证结果: {RESULTS['pass']} 通过 / {RESULTS['fail']} 失败 ====")
    if FAILURES:
        print("失败项:")
        for item in FAILURES:
            print(f"  - {item}")
    return 0 if RESULTS["fail"] == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
