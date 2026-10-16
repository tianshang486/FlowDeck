"""FlowDeck HTTP API 层验证脚本。

用法：d:/py/FlowDeck/.venv/Scripts/python.exe scripts/verify_api.py

覆盖：进程内 TestClient 全契约端点（含 WebSocket 实时日志、pause→SKIPPED、
notifications CRUD 与 yaml 保护、SPA fallback）、uvicorn 子进程冒烟。
"""

import asyncio
import json
import logging
import os
import shutil
import subprocess
import sys
import tempfile
import time
import warnings
from pathlib import Path

warnings.filterwarnings("ignore", category=DeprecationWarning)

ROOT = Path(__file__).resolve().parent.parent
TMP = Path(tempfile.mkdtemp(prefix="flowdeck_verify_api_"))

# ---------------------------------------------------------------------------
# 环境隔离 + SPA 临时静态站点（均必须在 import flowdeck / get_app 之前完成）
# ---------------------------------------------------------------------------

os.environ["FLOWDECK_DATABASE_URL"] = f"sqlite:///{(TMP / 'verify.db').as_posix()}"
os.environ["FLOWDECK_STORAGE_DIR"] = str(TMP / "storage")

STATIC_DIR = ROOT / "src" / "flowdeck" / "static"  # 与 API 挂载目录一致（api/__init__.py 的 _STATIC_DIR）
SPA_MARKER = "FlowDeck SPA TEST INDEX"

# 临时测试页写入真实构建产物目录：写前逐文件字节级备份、结束后恢复，绝不整目录删除
_static_dir_created = not STATIC_DIR.is_dir()
SPA_TEST_FILES = {
    "index.html": f"<!doctype html><html><body>{SPA_MARKER}</body></html>",
    "assets/app.js": "console.log('flowdeck');",
}
_backups = {}
STATIC_DIR.mkdir(parents=True, exist_ok=True)
(STATIC_DIR / "assets").mkdir(exist_ok=True)
for _rel, _text in SPA_TEST_FILES.items():
    _target = STATIC_DIR / _rel
    _backups[_rel] = _target.read_bytes() if _target.is_file() else None
    _target.write_bytes(_text.encode("utf-8"))


def _cleanup_static() -> None:
    for _rel, _original in _backups.items():
        _target = STATIC_DIR / _rel
        if _original is None:
            if _target.is_file():
                _target.unlink()
        else:
            _target.write_bytes(_original)
    if _static_dir_created:
        shutil.rmtree(STATIC_DIR, ignore_errors=True)

import httpx  # noqa: E402
from apscheduler.triggers.cron import CronTrigger  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from pydantic import BaseModel  # noqa: E402

import flowdeck  # noqa: E402
from flowdeck import Trigger, register_pipeline, task  # noqa: E402
from flowdeck.database import repository  # noqa: E402
from flowdeck.logger import get_logger  # noqa: E402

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
# 测试 pipelines：秒级 cron + 带 pydantic params 的手动 pipeline + 必失败 pipeline
# ---------------------------------------------------------------------------


class DemoParams(BaseModel):
    name: str = "world"
    times: int = 2


@task
async def ws_loop():
    """持续 3 秒逐行输出日志（WebSocket 实时流测试用），并返回可查询数据。"""
    for i in range(15):
        await asyncio.sleep(0.2)
        get_logger().info("WS_TEST_MARKER %d", i)
    return {"marker": "WS_TEST_MARKER", "count": 15}


@task
def quick():
    return {"ok": True}


@task
def boom():
    raise RuntimeError("boom for verify")


register_pipeline(
    id="cron_seconds",
    tasks=[quick],
    triggers=[Trigger(id="every_second", schedule=CronTrigger(second="*"))],
)
register_pipeline(id="manual_params", tasks=[ws_loop], params=DemoParams)
register_pipeline(id="always_fail", tasks=[boom])


def wait_status(client, run_id, statuses, timeout=25):
    deadline = time.time() + timeout
    run = {}
    while time.time() < deadline:
        run = client.get(f"/api/runs/{run_id}").json()
        if run.get("status") in statuses:
            break
        time.sleep(0.2)
    return run


def test_health(client):
    print("== health ==")
    r = client.get("/api/health")
    check("GET /api/health 200", r.status_code == 200, f"got {r.status_code}")
    data = r.json()
    check("health 字段", data.get("status") == "ok" and "version" in data, str(data))
    tz = data.get("server_timezone") or {}
    offset = (tz.get("utc_offset") or "") if isinstance(tz, dict) else ""
    check("health 带 server_timezone（name+offset）",
          isinstance(tz, dict) and offset.startswith(("+", "-")) and "name" in tz, str(tz))
    check("health 带 timezone_mismatch 标志", isinstance(data.get("timezone_mismatch"), bool),
          str(data.get("timezone_mismatch")))


def test_pipelines_list(client):
    print("== pipelines 列表 ==")
    r = client.get("/api/pipelines")
    check("GET /api/pipelines 200", r.status_code == 200, f"got {r.status_code}")
    data = r.json()
    check("返回 pipelines 键", "pipelines" in data)
    items = data.get("pipelines", [])
    ids = {p.get("id") for p in items}
    check("包含 3 个测试 pipeline", ids == {"cron_seconds", "manual_params", "always_fail"}, str(ids))

    expected_keys = {
        "id", "name", "description", "task_count", "has_params",
        "timeout_seconds", "paused", "resume_at", "triggers", "last_run", "next_run_time",
    }
    check("pipeline 字段齐全", all(expected_keys <= set(p) for p in items))
    trigger_keys = {"id", "name", "paused", "disabled", "schedule_desc", "next_run_time"}
    check("trigger 字段齐全", all(trigger_keys <= set(t) for p in items for t in p["triggers"]))

    by_id = {p["id"]: p for p in items}
    check("manual_params.has_params=True", by_id["manual_params"]["has_params"] is True)
    check("cron_seconds trigger 有 next_run_time", by_id["cron_seconds"]["triggers"][0]["next_run_time"] is not None)
    check("cron_seconds pipeline next_run_time 非 null", by_id["cron_seconds"]["next_run_time"] is not None)
    check("always_fail 无 trigger/next_run_time 为 null",
          by_id["always_fail"]["triggers"] == [] and by_id["always_fail"]["next_run_time"] is None)


def test_pipeline_detail(client):
    print("== pipeline 详情 ==")
    r = client.get("/api/pipelines/manual_params")
    check("GET /api/pipelines/manual_params 200", r.status_code == 200, f"got {r.status_code}")
    data = r.json()
    check("tasks 列表", data.get("tasks", [{}])[0].get("id") == "ws_loop")
    schema = data.get("params_schema")
    check("params_schema 含 name/times",
          isinstance(schema, dict) and {"name", "times"} <= set(schema.get("properties", {})))

    r404 = client.get("/api/pipelines/nope")
    check("未知 pipeline 404", r404.status_code == 404, f"got {r404.status_code}")


def test_run_and_artifacts(client):
    print("== 手动运行 / 校验 / WebSocket / logs / data / task_runs ==")
    # 参数校验失败 → 422
    r = client.post("/api/pipelines/manual_params/run", json={"params": {"times": "abc"}})
    check("非法 params 422", r.status_code == 422, f"got {r.status_code} {r.text[:120]}")
    check("422 detail 带原因", "times" in json.dumps(r.json().get("detail", ""), ensure_ascii=False))

    check("未知 pipeline run 404",
          client.post("/api/pipelines/nope/run", json={}).status_code == 404)

    # 默认参数运行
    r_default = client.post("/api/pipelines/manual_params/run", json={})
    check("默认参数 run 200", r_default.status_code == 200, r_default.text[:120])

    # 带 params 运行（用于 input_params / WS / logs / data 断言）
    r = client.post(
        "/api/pipelines/manual_params/run",
        json={"params": {"name": "flowdeck", "times": 3}},
    )
    check("带参数 run 200", r.status_code == 200, r.text[:120])
    run_id = r.json().get("run_id")
    check("返回 run_id", isinstance(run_id, int), str(run_id))

    # WebSocket 实时日志（任务持续 3s，连接后 0.4s 内必收到 marker 行）。
    # broadcaster 为全局广播（不按 run_id 过滤）：并发 cron pipeline 的日志行
    # 可能抢先到达，循环接收直到目标 run 的 marker 行（100 行上限防呆）。
    ws_line = None
    with client.websocket_connect(f"/api/ws/logs/{run_id}") as ws:
        for _ in range(100):
            line = ws.receive_text()
            if "WS_TEST_MARKER" in line:
                ws_line = line
                break
    check("WebSocket 收到实时日志行", "WS_TEST_MARKER" in (ws_line or ""), str(ws_line)[:160])

    run = wait_status(client, run_id, {"succeeded", "failed"})
    check("run 最终 SUCCEEDED", run.get("status") == "succeeded", str(run.get("status")))
    check("input_params 回读", run.get("input_params") == {"name": "flowdeck", "times": 3}, str(run.get("input_params")))

    task_runs = run.get("task_runs", [])
    check("task_runs 含 ws_loop succeeded",
          any(t.get("task_id") == "ws_loop" and t.get("status") == "succeeded" for t in task_runs),
          str(task_runs)[:160])

    r_logs = client.get(f"/api/runs/{run_id}/logs")
    check("GET logs 200", r_logs.status_code == 200, f"got {r_logs.status_code}")
    check("logs text/plain", r_logs.headers.get("content-type", "").startswith("text/plain"))
    check("logs 含 WS_TEST_MARKER", "WS_TEST_MARKER" in r_logs.text)
    check("logs 为 JSONL（首行可解析为 JSON）",
          bool(r_logs.text.strip()) and isinstance(json.loads(r_logs.text.splitlines()[0]), dict))
    check("缺失日志文件返回空字符串 200",
          client.get("/api/runs/99999999/logs").text == "")

    r_data = client.get(f"/api/runs/{run_id}/data/ws_loop")
    check("GET task data 200", r_data.status_code == 200, f"got {r_data.status_code}")
    check("task data 内容", r_data.json() == {"marker": "WS_TEST_MARKER", "count": 15}, r_data.text[:120])
    check("缺失 task data 404",
          client.get(f"/api/runs/{run_id}/data/nope").status_code == 404)

    # last_run 摘要出现在列表里
    items = client.get("/api/pipelines").json()["pipelines"]
    last_run = next(p for p in items if p["id"] == "manual_params")["last_run"]
    check("last_run 摘要字段",
          last_run and {"id", "status", "start_time", "duration", "reason"} <= set(last_run), str(last_run))


def test_runs_list(client):
    print("== runs 列表 ==")
    r = client.get("/api/runs", params={"page": 1, "page_size": 5})
    check("GET /api/runs 200", r.status_code == 200, f"got {r.status_code}")
    data = r.json()
    check("items/total 结构", isinstance(data.get("items"), list) and data.get("total", 0) >= 1)
    check("page_size 生效", len(data["items"]) <= 5)

    r = client.get("/api/runs", params={"pipeline_id": "manual_params"})
    check("pipeline_id 过滤", all(i["pipeline_id"] == "manual_params" for i in r.json()["items"]))

    check("未知 run 404", client.get("/api/runs/99999999").status_code == 404)

    # 失败 run：列表过滤 + 详情 error
    r_fail = client.post("/api/pipelines/always_fail/run", json={})
    fail_id = r_fail.json()["run_id"]
    run = wait_status(client, fail_id, {"failed"})
    check("always_fail 最终 FAILED", run.get("status") == "failed", str(run.get("status")))
    check("error 含 traceback 原因", "boom" in (run.get("error") or ""))
    r = client.get("/api/runs", params={"status": "failed"})
    check("status=failed 过滤", r.json()["total"] >= 1 and all(i["status"] == "failed" for i in r.json()["items"]))


def test_pause_resume(client):
    print("== pipeline 暂停 → SKIPPED ==")
    r = client.post("/api/pipelines/cron_seconds/pause")
    check("pause 返回 paused=true", r.status_code == 200 and r.json().get("paused") is True, r.text[:120])

    item = next(p for p in client.get("/api/pipelines").json()["pipelines"] if p["id"] == "cron_seconds")
    check("列表 paused=true", item["paused"] is True)
    check("暂停后 trigger next_run_time=null", item["triggers"][0]["next_run_time"] is None)
    check("暂停后 pipeline next_run_time=null", item["next_run_time"] is None)

    time.sleep(2.5)
    r = client.get("/api/runs", params={"pipeline_id": "cron_seconds", "status": "skipped"})
    check("暂停期间 cron 触发产生 SKIPPED run", r.json()["total"] >= 1, f"total={r.json()['total']}")

    r = client.post("/api/pipelines/cron_seconds/resume")
    check("resume 返回 paused=false", r.status_code == 200 and r.json().get("paused") is False, r.text[:120])
    check("未知 pipeline pause 404", client.post("/api/pipelines/nope/pause").status_code == 404)


def test_pause_resume_at(client):
    print("== 定时暂停（resume_at） ==")
    from datetime import datetime, timedelta

    target = (datetime.now() + timedelta(minutes=30)).strftime("%Y-%m-%d %H:%M")
    r = client.post("/api/pipelines/cron_seconds/pause", json={"resume_at": target})
    check("pause(resume_at) 返回 paused=true+resume_at",
          r.status_code == 200 and r.json().get("paused") is True and r.json().get("resume_at"), r.text[:160])

    item = next(p for p in client.get("/api/pipelines").json()["pipelines"] if p["id"] == "cron_seconds")
    check("列表 resume_at 回显", bool(item.get("resume_at")), str(item.get("resume_at")))
    check("暂停中 pipeline next_run_time=null", item["next_run_time"] is None)

    r = client.post("/api/pipelines/cron_seconds/pause", json={"resume_at": "2020-01-01 00:00"})
    check("过去时间 resume_at 422", r.status_code == 422, f"got {r.status_code}")
    r = client.post("/api/pipelines/cron_seconds/pause", json={"resume_at": "not-a-date"})
    check("非法 resume_at 422", r.status_code == 422, f"got {r.status_code}")

    r = client.post("/api/pipelines/cron_seconds/resume")
    check("resume 清空 resume_at",
          r.status_code == 200 and r.json() == {"paused": False, "resume_at": None}, r.text[:120])


def test_batch_ops(client):
    print("== 批量暂停/恢复 ==")
    from datetime import datetime, timedelta

    ids = ["cron_seconds", "manual_params", "always_fail"]
    r = client.post("/api/pipelines/batch-pause", json={"ids": ids})
    check("batch-pause 返回 updated=3", r.status_code == 200 and r.json().get("updated") == 3, r.text[:120])
    items = {p["id"]: p for p in client.get("/api/pipelines").json()["pipelines"]}
    check("批量暂停后全部 paused", all(items[i]["paused"] for i in ids))

    target = (datetime.now() + timedelta(hours=1)).strftime("%Y-%m-%d %H:%M")
    r = client.post("/api/pipelines/batch-pause", json={"ids": ids[:2], "resume_at": target})
    check("batch-pause 带统一 resume_at",
          r.status_code == 200 and r.json().get("resume_at"), r.text[:160])
    items = {p["id"]: p for p in client.get("/api/pipelines").json()["pipelines"]}
    iso_target = target.replace(" ", "T")  # API 序列化为 ISO（2026-10-15T17:24:00）
    check("前两个 pipeline resume_at=统一值",
          all(str(items[i].get("resume_at") or "").startswith(iso_target) for i in ids[:2]),
          str({i: items[i].get("resume_at") for i in ids[:2]}))
    check("第三个 pipeline resume_at 不变（None）", items[ids[2]].get("resume_at") is None)

    r = client.post("/api/pipelines/batch-resume", json={"ids": ids})
    check("batch-resume 返回 updated=3", r.status_code == 200 and r.json().get("updated") == 3, r.text[:120])
    items = {p["id"]: p for p in client.get("/api/pipelines").json()["pipelines"]}
    check("批量恢复后全部 paused=false", all(not items[i]["paused"] for i in ids))
    check("批量恢复后 resume_at 全部清空", all(items[i].get("resume_at") is None for i in ids))

    r = client.post("/api/pipelines/batch-pause", json={"ids": ["nope_1", "nope_2"]})
    check("batch-pause 含未知 id 404", r.status_code == 404 and "nope_1" in r.text, r.text[:120])


def test_system(client):
    print("== system：存储/清理/设置 ==")
    r = client.get("/api/system/storage")
    check("GET /api/system/storage 200", r.status_code == 200, f"got {r.status_code}")
    data = r.json()
    check("storage 结构", {"dirs", "db_runs", "expired_runs", "retention_days", "retention_enabled"} <= set(data)
          and {"logs", "data", "total"} <= set(data.get("dirs", {})), str(data)[:200])
    check("total.bytes/files 为非负整数",
          isinstance(data["dirs"]["total"]["bytes"], int) and isinstance(data["dirs"]["total"]["files"], int))

    r = client.get("/api/system/settings")
    check("GET /api/system/settings 200", r.status_code == 200 and "retention_days" in r.json(), r.text[:120])

    r = client.put("/api/system/settings", json={"retention_days": 7})
    check("PUT retention_days=7 生效", r.status_code == 200 and r.json().get("retention_days") == 7, r.text[:120])
    check("GET 回读=7", client.get("/api/system/settings").json().get("retention_days") == 7)
    check("storage 的 retention_days 同步=7",
          client.get("/api/system/storage").json().get("retention_days") == 7)

    r = client.put("/api/system/settings", json={"retention_days": 0})
    check("PUT retention_days=0（关闭清理）", r.status_code == 200 and r.json().get("retention_days") == 0, r.text[:120])
    r = client.put("/api/system/settings", json={"retention_days": -1})
    check("PUT 负数 422", r.status_code == 422, f"got {r.status_code}")

    # display_tz（时区显示模式入库）
    r = client.put("/api/system/settings", json={"display_tz": "utc"})
    check("PUT display_tz=utc 生效", r.status_code == 200 and r.json().get("display_tz") == "utc", r.text[:120])
    check("GET 回读 display_tz=utc", client.get("/api/system/settings").json().get("display_tz") == "utc")
    r = client.put("/api/system/settings", json={"display_tz": "mars"})
    check("PUT 非法 display_tz 422", r.status_code == 422, f"got {r.status_code}")
    client.put("/api/system/settings", json={"display_tz": "server"})

    r = client.post("/api/system/cleanup")
    check("POST /api/system/cleanup 200", r.status_code == 200, r.text[:160])
    data = r.json()
    check("cleanup 返回统计", {"deleted_runs", "deleted_files", "disabled"} <= set(data), str(data))
    check("retention=0 时 cleanup disabled=true", data.get("disabled") is True)

    client.put("/api/system/settings", json={"retention_days": 7})
    r = client.post("/api/system/cleanup")
    check("retention=7 时 cleanup disabled=false", r.status_code == 200 and r.json().get("disabled") is False, r.text[:160])

    # 恢复默认 90，避免影响后续用例
    client.put("/api/system/settings", json={"retention_days": 90})


def test_trigger_disable(client):
    print("== trigger 禁用/启用 ==")
    r = client.post("/api/pipelines/cron_seconds/triggers/every_second/disable")
    check("disable 返回 disabled=true", r.status_code == 200 and r.json() == {"disabled": True}, r.text[:120])

    item = next(p for p in client.get("/api/pipelines").json()["pipelines"] if p["id"] == "cron_seconds")
    trig = item["triggers"][0]
    check("列表 trigger disabled=true", trig["disabled"] is True)
    check("禁用后 trigger next_run_time=null", trig["next_run_time"] is None)

    r = client.post("/api/pipelines/cron_seconds/triggers/every_second/enable")
    check("enable 返回 disabled=false", r.status_code == 200 and r.json() == {"disabled": False}, r.text[:120])
    check("未知 trigger 404",
          client.post("/api/pipelines/cron_seconds/triggers/nope/disable").status_code == 404)
    check("未知 pipeline 的 trigger 404",
          client.post("/api/pipelines/nope/triggers/x/disable").status_code == 404)


def test_next_runs_and_stats(client):
    print("== next-runs / stats ==")
    r = client.get("/api/pipelines/cron_seconds/next-runs", params={"count": 3})
    check("GET next-runs 200", r.status_code == 200, f"got {r.status_code}")
    trig = r.json()["triggers"][0]
    check("next-runs 字段", {"trigger_id", "name", "paused", "disabled", "next_runs"} <= set(trig))
    check("cron next_runs 长度=3", len(trig["next_runs"]) == 3, str(trig["next_runs"]))

    r = client.get("/api/pipelines/manual_params/next-runs")
    check("无 trigger pipeline next-runs 为空列表", r.json() == {"triggers": []})

    r = client.get("/api/pipelines/cron_seconds/stats", params={"days": 7})
    check("GET stats 200", r.status_code == 200, f"got {r.status_code}")
    data = r.json()
    check("stats daily/runs", "daily" in data and len(data.get("runs", [])) >= 1)
    check("stats 未知 pipeline 404", client.get("/api/pipelines/nope/stats").status_code == 404)


def test_dashboard(client):
    print("== dashboard summary ==")
    r = client.get("/api/dashboard/summary")
    check("GET /api/dashboard/summary 200", r.status_code == 200, f"got {r.status_code}")
    data = r.json()
    bucket_keys = {"total", "succeeded", "failed", "running", "skipped"}
    check("today/week 桶字段", bucket_keys <= set(data.get("today", {})) and bucket_keys <= set(data.get("week", {})))
    check("today.total 为各状态之和",
          data["today"]["total"] >= data["today"]["succeeded"] + data["today"]["failed"] + data["today"]["skipped"])
    check("today.failed>=1", data["today"]["failed"] >= 1, str(data["today"]))
    check("recent_failed 含 pipeline_id",
          any(item.get("pipeline_id") == "always_fail" for item in data.get("recent_failed", [])),
          str(data.get("recent_failed"))[:160])

    upcoming = data.get("upcoming", [])
    entry = next((u for u in upcoming if u["pipeline_id"] == "cron_seconds"), None)
    check("upcoming 含活跃 cron_seconds", entry is not None, str(upcoming)[:200])
    if entry:
        check("upcoming 字段", {"pipeline_id", "name", "trigger_id", "next_run_time"} <= set(entry))
    times = [u["next_run_time"] for u in upcoming]
    check("upcoming 按 next_run_time 升序", times == sorted(times))

    # 暂停后 upcoming 应排除该 pipeline
    client.post("/api/pipelines/cron_seconds/pause")
    data2 = client.get("/api/dashboard/summary").json()
    check("暂停 pipeline 不在 upcoming",
          all(u["pipeline_id"] != "cron_seconds" for u in data2["upcoming"]))
    client.post("/api/pipelines/cron_seconds/resume")


def test_notifications(client):
    print("== notifications CRUD ==")
    r = client.get("/api/notifications")
    check("GET /api/notifications 200", r.status_code == 200, f"got {r.status_code}")
    check("返回 rules 键", "rules" in r.json())
    base_total = len(r.json()["rules"])

    payload = {"name": "rule-api", "events": ["failed"], "webhook_url": "http://127.0.0.1:9/hook"}
    r = client.post("/api/notifications", json=payload)
    check("POST 建规则 200", r.status_code == 200, f"got {r.status_code} {r.text[:160]}")
    created = r.json()
    check("创建返回 id 且 source=ui",
          isinstance(created.get("id"), int) and created.get("source") == "ui", str(created))
    rule_id = created.get("id")

    r = client.post(
        "/api/notifications",
        json={"name": "rule-2", "events": ["succeeded"], "webhook_url": "http://127.0.0.1:9/hook",
              "template": "wecom_text", "enabled": False,
              "mentioned_list": ["@all", "ZhaiXiaoLong"]},
    )
    second_id = r.json().get("id")
    check("列表数量 +2", len(client.get("/api/notifications").json()["rules"]) == base_total + 2)
    rule2 = next(r for r in client.get("/api/notifications").json()["rules"] if r["id"] == second_id)
    check("mentioned_list 持久化（@all+成员）",
          rule2.get("mentioned_list") == ["@all", "ZhaiXiaoLong"], str(rule2.get("mentioned_list")))

    r = client.put(f"/api/notifications/{rule_id}", json={**payload, "name": "rule-api-2"})
    check("PUT 更新 200 且改名", r.status_code == 200 and r.json()["name"] == "rule-api-2", r.text[:160])

    r = client.put(f"/api/notifications/{rule_id}",
                   json={"name": "bad", "events": ["nope"], "webhook_url": "http://x/"})
    check("非法 events 422", r.status_code == 422, f"got {r.status_code}")

    check("PUT 未知规则 404", client.put("/api/notifications/999999", json=payload).status_code == 404)
    check("DELETE 未知规则 404", client.delete("/api/notifications/999999").status_code == 404)

    # yaml 规则保护：直接向 DB 插入 source=yaml 的行
    yaml_row = repository.create_rule({**payload, "source": "yaml"})
    check("yaml 规则 PUT 400", client.put(f"/api/notifications/{yaml_row.id}", json=payload).status_code == 400)
    check("yaml 规则 DELETE 400", client.delete(f"/api/notifications/{yaml_row.id}").status_code == 400)
    repository.delete_rule(yaml_row.id)

    r = client.delete(f"/api/notifications/{rule_id}")
    check("DELETE ui 规则 200", r.status_code == 200 and r.json() == {"ok": True}, r.text[:120])
    client.delete(f"/api/notifications/{second_id}")
    check("删除后数量还原", len(client.get("/api/notifications").json()["rules"]) == base_total)


def test_spa_fallback(client):
    print("== SPA fallback ==")
    r = client.get("/pipelines/some-history-route")
    check("history 路由 200", r.status_code == 200, f"got {r.status_code}")
    check("返回 index.html 内容", SPA_MARKER in r.text, r.text[:120])

    r = client.get("/")
    check("根路径 200 index.html", r.status_code == 200 and SPA_MARKER in r.text)

    r = client.get("/assets/app.js")
    check("静态资源直出", r.status_code == 200 and "console.log" in r.text, f"got {r.status_code}")

    check("/api 未知路径 404 不回退", client.get("/api/nonexistent").status_code == 404)
    check("openapi.json 未被 catch-all 吞掉", client.get("/openapi.json").status_code == 200)


def test_subprocess() -> None:
    print("== uvicorn 子进程冒烟 ==")
    proc = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "flowdeck:get_app", "--factory", "--port", "8766"],
        cwd=str(ROOT),
        env=os.environ.copy(),
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        healthy = False
        deadline = time.time() + 30
        while time.time() < deadline:
            if proc.poll() is not None:
                break
            try:
                if httpx.get("http://127.0.0.1:8766/api/health", timeout=2).status_code == 200:
                    healthy = True
                    break
            except httpx.HTTPError:
                time.sleep(0.3)
        check("子进程 /api/health 可达", healthy, f"poll={proc.poll()}")

        if healthy:
            r = httpx.get("http://127.0.0.1:8766/api/pipelines", timeout=5)
            check("子进程 /api/pipelines 200",
                  r.status_code == 200 and "pipelines" in r.json(), f"got {r.status_code}")
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()


def test_cleanup_full_wipe(client):
    """days=0 全量清空（初始化语义）。放最后跑：会删光全部 runs，影响依赖历史的用例。"""
    print("== cleanup days=0 全量清空 ==")
    r = client.post("/api/system/cleanup", json={"days": -1})
    check("cleanup days=-1 422", r.status_code == 422, f"got {r.status_code}")
    r = client.post("/api/system/cleanup", json={"days": 0})
    check("cleanup days=0 200", r.status_code == 200, r.text[:160])
    data = r.json()
    check("days=0 返回统计且 disabled=false",
          {"retention_days", "deleted_runs", "deleted_files", "disabled"} <= set(data)
          and data["disabled"] is False, str(data))
    check("days=0 删除了历史 runs（deleted_runs>=1）", data.get("deleted_runs", 0) >= 1, str(data))


def main() -> int:
    print(f"临时环境: {TMP}")
    try:
        app = flowdeck.get_app()
        with TestClient(app) as client:
            test_health(client)
            test_pipelines_list(client)
            test_pipeline_detail(client)
            test_run_and_artifacts(client)
            test_runs_list(client)
            test_pause_resume(client)
            test_pause_resume_at(client)
            test_batch_ops(client)
            test_system(client)
            test_trigger_disable(client)
            test_next_runs_and_stats(client)
            test_dashboard(client)
            test_notifications(client)
            test_spa_fallback(client)
            test_cleanup_full_wipe(client)
        test_subprocess()
    finally:
        _cleanup_static()
        # 释放日志 FileHandler 与全局 Engine 连接池
        # （否则 run 日志 / sqlite 句柄占用导致 Windows 下 rmtree 失败遗留 TMP）
        logging.shutdown()
        try:
            repository.get_engine().dispose()
        except Exception:
            pass
        for _ in range(3):
            try:
                shutil.rmtree(TMP)
                break
            except OSError:
                time.sleep(0.5)
        else:
            shutil.rmtree(TMP, ignore_errors=True)

    print(f"\n==== 验证结果: {RESULTS['pass']} 通过 / {RESULTS['fail']} 失败 ====")
    if FAILURES:
        print("失败项:")
        for item in FAILURES:
            print(f"  - {item}")
    return 0 if RESULTS["fail"] == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
