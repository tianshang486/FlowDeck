"""FlowDeck HTTP API 层验证脚本。

用法：d:/py/FlowDeck/.venv/Scripts/python.exe scripts/verify_api.py

覆盖：进程内 TestClient 全契约端点（含 WebSocket 实时日志、pause→SKIPPED、
notifications CRUD 与 yaml 保护、SPA fallback、UI 任务 CRUD/预览/校验、
run 重跑与断点续跑）、uvicorn 子进程冒烟。
"""

import asyncio
import http.server
import json
import logging
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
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
from flowdeck.orchestrator import orchestrator  # noqa: E402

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


@task
def chain_step1():
    return {"step": 1}


@task
def chain_step2():
    raise RuntimeError("chain boom for resume verify")


register_pipeline(id="resume_chain", tasks=[chain_step1, chain_step2])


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
    check("包含 4 个测试 pipeline",
          ids == {"cron_seconds", "manual_params", "always_fail", "resume_chain"}, str(ids))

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

    # expected_utc_offset（时区校验期望偏移入库）
    r = client.get("/api/system/settings")
    check("settings 含 expected_utc_offset/allowed_origins/auth/startup_config",
          {"expected_utc_offset", "allowed_origins", "auth", "startup_config"} <= set(r.json()), r.text[:160])
    check("startup_config 含 database_url/storage_dir",
          {"database_url", "storage_dir"} <= set(r.json().get("startup_config", {})), r.text[:160])
    _orig_offset = r.json().get("expected_utc_offset") or ""

    r = client.put("/api/system/settings", json={"expected_utc_offset": "+08:00"})
    check("PUT expected_utc_offset=+08:00 生效",
          r.status_code == 200 and r.json().get("expected_utc_offset") == "+08:00", r.text[:120])
    r = client.put("/api/system/settings", json={"expected_utc_offset": "8小时"})
    check("PUT 非法 offset 422", r.status_code == 422, f"got {r.status_code}")
    r = client.put("/api/system/settings", json={"expected_utc_offset": ""})
    check("PUT 空串 offset（关闭检测）生效",
          r.status_code == 200 and r.json().get("expected_utc_offset") == "", r.text[:120])
    client.put("/api/system/settings", json={"expected_utc_offset": _orig_offset})

    # allowed_origins（CORS 入库；去空白/去重/跳空行）
    r = client.put(
        "/api/system/settings",
        json={"allowed_origins": ["http://localhost:8655", " https://a.example.com ", "http://localhost:8655", ""]},
    )
    check("PUT allowed_origins 规范化（trim+去重+跳空行）",
          r.status_code == 200
          and r.json().get("allowed_origins") == ["http://localhost:8655", "https://a.example.com"],
          r.text[:200])
    r = client.put("/api/system/settings", json={"allowed_origins": ["ftp://x"]})
    check("PUT 非法来源 422", r.status_code == 422, f"got {r.status_code}")
    r = client.put("/api/system/settings", json={"allowed_origins": ["  ", ""]})
    check("PUT 全空白来源 422", r.status_code == 422, f"got {r.status_code}")

    # auth（Basic 认证入库：密码不回显、不传密码沿用、关闭保留凭证）
    r = client.put("/api/system/settings", json={"auth": {"enabled": True, "username": "u1"}})
    check("启用认证缺密码 422", r.status_code == 422, f"got {r.status_code}")
    r = client.put(
        "/api/system/settings", json={"auth": {"enabled": True, "username": "u1", "password": "p1"}}
    )
    auth = r.json().get("auth", {})
    check("启用认证生效 source=db", r.status_code == 200 and auth.get("enabled") is True
          and auth.get("username") == "u1" and auth.get("source") == "db", r.text[:160])
    check("密码不回显（has_password=true）", auth.get("has_password") is True and "p1" not in r.text, r.text[:200])
    # 启用后所有请求需要凭证：带 Basic 凭证继续操作
    r = client.put("/api/system/settings", json={"auth": {"enabled": True, "username": "u2"}},
                   auth=("u1", "p1"))
    auth = r.json().get("auth", {})
    check("不传密码沿用已存密码", r.status_code == 200 and auth.get("username") == "u2"
          and auth.get("has_password") is True, r.text[:160])
    r = client.put("/api/system/settings", json={"auth": {"enabled": False}}, auth=("u2", "p1"))
    auth = r.json().get("auth", {})
    check("关闭认证保留凭证", r.status_code == 200 and auth.get("enabled") is False
          and auth.get("has_password") is True, r.text[:160])
    # 关闭状态下无需凭证即可访问，且仍可更新配置（凭证保留在 DB）
    r = client.put("/api/system/settings", json={"auth": {"enabled": False, "username": "u3", "password": "p3"}})
    check("关闭状态下无需凭证", r.status_code == 200, f"got {r.status_code}")
    check("关闭态 username 仍更新", r.json().get("auth", {}).get("username") == "u3", r.text[:160])
    # 清理 DB 认证配置行，恢复 source=none，避免影响后续用例
    from flowdeck.database import models
    with repository.SessionLocal() as db:
        db.query(models.AppSetting).filter(
            models.AppSetting.key == repository.SETTING_AUTH_CONFIG
        ).delete()
        db.commit()
    r = client.get("/api/system/settings")
    check("删除 DB 行后 auth.source=none", r.json().get("auth", {}).get("source") == "none", r.text[:160])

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


_SERVER_RECEIVED: list = []
"""验证 HTTP 服务收到的请求列表（main 起服务后绑定为该服务的 received）。"""


def _start_verify_http_server():
    """起一个 stdlib ThreadingHTTPServer（随机端口）供 HTTP 任务验证。

    返回 ``(httpd, base_url, received)``；``received`` 记录每个收到的请求
    （method / path / query / headers / body），供断言变量渲染与认证头。
    """
    received: list = []

    class Handler(http.server.BaseHTTPRequestHandler):
        server_version = "FlowDeckVerify/1.0"
        protocol_version = "HTTP/1.1"

        def log_message(self, *args):  # 静音访问日志
            pass

        def _send_json(self, status, payload):
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("X-Verify-Header", "present")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _handle(self, method):
            length = int(self.headers.get("Content-Length") or 0)
            raw = self.rfile.read(length) if length else b""
            parsed = urllib.parse.urlparse(self.path)
            query = dict(urllib.parse.parse_qsl(parsed.query, keep_blank_values=True))
            received.append(
                {
                    "method": method,
                    "path": parsed.path,
                    "query": query,
                    "headers": {k: v for k, v in self.headers.items()},
                    "body": raw.decode("utf-8", "replace"),
                }
            )
            if parsed.path == "/ok":
                self._send_json(200, {"code": 0, "msg": "ok", "items": [1, 2, 3]})
            elif parsed.path == "/echo":
                try:
                    parsed_body = json.loads(raw.decode("utf-8")) if raw else None
                except ValueError:
                    parsed_body = raw.decode("utf-8", "replace")
                self._send_json(
                    200,
                    {
                        "method": method,
                        "query": query,
                        "body": parsed_body,
                        "auth": self.headers.get("Authorization"),
                        "custom": self.headers.get("X-Custom"),
                    },
                )
            elif parsed.path == "/slow":
                time.sleep(float(query.get("seconds") or "2"))
                self._send_json(200, {"code": 0})
            elif parsed.path == "/500":
                self._send_json(500, {"code": 500, "msg": "boom"})
            elif parsed.path == "/redirect":
                self.send_response(302)
                self.send_header("Location", "/ok")
                self.send_header("Content-Length", "0")
                self.end_headers()
            elif parsed.path == "/big":
                self._send_json(200, {"blob": "x" * 40000})
            elif parsed.path == "/token":
                self._send_json(
                    200, {"access_token": "tok-oauth-verify", "expires_in": 3600}
                )
            else:
                self._send_json(404, {"msg": "not found"})

        do_GET = lambda self: self._handle("GET")  # noqa: E731
        do_POST = lambda self: self._handle("POST")  # noqa: E731
        do_PUT = lambda self: self._handle("PUT")  # noqa: E731
        do_PATCH = lambda self: self._handle("PATCH")  # noqa: E731
        do_DELETE = lambda self: self._handle("DELETE")  # noqa: E731

    httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    port = httpd.server_address[1]
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    return httpd, f"http://127.0.0.1:{port}", received


def _install_verify_credentials(base_url: str) -> None:
    """把 5 个凭证塞进配置（模拟用户 yaml），密文只在这里出现。"""
    from flowdeck.config import (
        ApiKeyCredential,
        BasicCredential,
        BearerCredential,
        OAuth2ClientCredentials,
        settings,
    )

    settings.api_credentials.update(
        {
            "verify_basic": BasicCredential(
                type="basic", username="alice", password="pw-basic-secret"
            ),
            "verify_bearer": BearerCredential(type="bearer", token="tok-bearer-secret"),
            "verify_key_header": ApiKeyCredential(
                type="api_key", key="X-API-Key", value="key-header-secret", in_="header"
            ),
            "verify_key_query": ApiKeyCredential(
                type="api_key", key="api_key", value="key-query-secret", in_="query"
            ),
            "verify_oauth": OAuth2ClientCredentials(
                type="oauth2_client_credentials",
                token_url=f"{base_url}/token",
                client_id="cid",
                client_secret="cs-secret",
                scope="read",
            ),
        }
    )


# 凭证密文集合：任何 UI 任务工具的响应体里都不允许出现
VERIFY_SECRETS = (
    "pw-basic-secret",
    "tok-bearer-secret",
    "key-header-secret",
    "key-query-secret",
    "cs-secret",
)


def _http_request(url: str, **overrides) -> dict:
    """构造一份合法的 HttpRequestSpec dict（默认最简，按需覆盖）。"""
    spec = {
        "version": 1,
        "method": "GET",
        "url": url,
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
        "verify": {"status_codes": "200-299", "json_checks": []},
        "response": {
            "truncate_kb": 16,
            "capture_headers": [],
            "store_body": "json",
        },
    }
    spec.update(overrides)
    return spec


def test_ui_credentials(client):
    print("== UI 任务：凭证列表（摘要不含密文） ==")
    r = client.get("/api/ui-pipelines/credentials")
    check("GET credentials 200", r.status_code == 200, r.text[:160])
    creds = {c["name"]: c for c in r.json().get("credentials", [])}
    check(
        "凭证摘要齐 5 条（4 种类型）",
        {"verify_basic", "verify_bearer", "verify_key_header",
         "verify_key_query", "verify_oauth"} <= set(creds),
        str(sorted(creds)),
    )
    check(
        "basic 摘要含用户名且 type=basic",
        creds["verify_basic"]["type"] == "basic"
        and "alice" in creds["verify_basic"]["summary"],
        str(creds["verify_basic"]),
    )
    check(
        "api_key(header) 摘要标明位置与键名",
        creds["verify_key_header"]["type"] == "api_key"
        and "X-API-Key" in creds["verify_key_header"]["summary"],
        str(creds["verify_key_header"]),
    )
    check(
        "oauth2 摘要含 token_url 不含 client_secret",
        creds["verify_oauth"]["type"] == "oauth2_client_credentials"
        and creds["verify_oauth"].get("token_url", "").endswith("/token"),
        str(creds["verify_oauth"]),
    )
    check(
        "凭证密文绝不出现在响应体（安全断言）",
        all(s not in r.text for s in VERIFY_SECRETS),
        r.text[:200],
    )


def test_ui_param_defs(client):
    print("== UI 任务：声明式动态参数（四类共用） ==")
    script = (
        "result = {\n"
        "    'region': '${region}',\n"
        "    'mandatory': '${mandatory}',\n"
        "    'date': '${data_date}',\n"
        "}\n"
    )
    defs = [
        {"name": "region", "default": "cn-east", "required": False,
         "description": "区域（有默认值）"},
        {"name": "mandatory", "default": None, "required": True,
         "description": "必填参数（无默认值）"},
    ]
    body = {
        "id": "api_ui_py_params",
        "name": "参数任务",
        "task_type": "python",
        "sql_text": script,
        "datasource": "",
        "cron": None,
        "param_defs": defs,
        "enabled": True,
    }
    r = client.post("/api/ui-pipelines", json=body)
    check("带 param_defs 创建 python 任务 200", r.status_code == 200, r.text[:200])
    check("创建返回 registered=true", r.json().get("registered") is True, r.text[:200])

    row = next(
        i for i in client.get("/api/ui-pipelines").json()["items"]
        if i["id"] == "api_ui_py_params"
    )
    check(
        "param_defs 原样回读",
        row["param_defs"] == defs,
        str(row["param_defs"]),
    )

    schema = client.get("/api/pipelines/api_ui_py_params").json().get("params_schema", {})
    props = (schema.get("properties") or schema.get("fields") or {})
    check(
        "params_schema 自动带自定义参数（立即运行弹窗零改动）",
        "region" in json.dumps(schema, ensure_ascii=False)
        and "mandatory" in json.dumps(schema, ensure_ascii=False),
        json.dumps(schema, ensure_ascii=False)[:200],
    )

    # 三级取值优先级：运行传入 > 参数默认值 > 内置时间变量
    r = client.post(
        "/api/pipelines/api_ui_py_params/run", json={"params": {"mandatory": "M1"}}
    )
    check("运行（只传必填）200", r.status_code == 200, r.text[:160])
    run_id = r.json()["run_id"]
    run = wait_status(client, run_id, {"succeeded", "failed"})
    check("运行成功（默认值兜住 region）", run.get("status") == "succeeded", str(run.get("status"))[:80])
    data = client.get(f"/api/runs/{run_id}/data/api_ui_py_params").json()
    check(
        "参数默认值生效（region=cn-east）",
        data.get("result", {}).get("region") == "cn-east",
        str(data)[:200],
    )
    check(
        "内置时间变量 data_date 生效（T-1）",
        re.match(r"\d{4}-\d{2}-\d{2}", data.get("result", {}).get("date", "")) is not None,
        str(data.get("result"))[:160],
    )

    r = client.post(
        "/api/pipelines/api_ui_py_params/run",
        json={"params": {"mandatory": "M1", "region": "cn-west"}},
    )
    run_id = r.json()["run_id"]
    run = wait_status(client, run_id, {"succeeded", "failed"})
    data = client.get(f"/api/runs/{run_id}/data/api_ui_py_params").json()
    check(
        "运行传入覆盖默认值（region=cn-west）",
        run.get("status") == "succeeded"
        and data.get("result", {}).get("region") == "cn-west",
        str(data)[:200],
    )

    # 缺必填 → 执行前报错（run FAILED，错误指明参数名）
    r = client.post("/api/pipelines/api_ui_py_params/run", json={"params": {}})
    run_id = r.json()["run_id"]
    run = wait_status(client, run_id, {"succeeded", "failed"})
    check(
        "缺必填参数 → run FAILED 且 error 指明参数名",
        run.get("status") == "failed" and "mandatory" in (run.get("error") or ""),
        str(run.get("error"))[:200],
    )

    # 嵌套默认值：default="${data_date}" 应解析为实际日期（而非字面量占位符）
    nested_body = {
        **body,
        "id": "api_ui_py_nested",
        "sql_text": "result = {'nd': '${nested_date}', 'dd': '${data_date}'}\n",
        "param_defs": [
            {"name": "nested_date", "default": "${data_date}", "required": False, "description": "嵌套默认值"},
        ],
    }
    check(
        "嵌套默认值任务创建 200",
        client.post("/api/ui-pipelines", json=nested_body).status_code == 200,
    )
    r = client.post("/api/pipelines/api_ui_py_nested/run", json={})
    run_id = r.json()["run_id"]
    run = wait_status(client, run_id, {"succeeded", "failed"})
    data = client.get(f"/api/runs/{run_id}/data/api_ui_py_nested").json()
    result = data.get("result", {})
    check(
        "嵌套默认值解析为实际日期（nd == dd 且非字面量）",
        run.get("status") == "succeeded"
        and result.get("nd") == result.get("dd")
        and "${" not in str(result.get("nd")),
        str(data)[:200],
    )

    # 未声明的 override 仍拒绝（合法名白名单）
    r = client.post(
        "/api/pipelines/api_ui_py_params/run",
        json={"params": {"mandatory": "M1", "nope": "x"}},
    )
    run_id = r.json()["run_id"]
    run = wait_status(client, run_id, {"succeeded", "failed"})
    check(
        "未声明变量 override → run FAILED 且错误含「未知的时间变量」",
        run.get("status") == "failed"
        and "未知的时间变量" in (run.get("error") or ""),
        str(run.get("error"))[:200],
    )

    # 非法参数定义：三种都应在创建时 422
    check(
        "参数名非法（1bad）→ 422",
        client.post(
            "/api/ui-pipelines",
            json={**body, "id": "api_ui_bad_pd1",
                  "param_defs": [{"name": "1bad", "default": None, "required": False, "description": ""}]},
        ).status_code == 422,
    )
    check(
        "参数名重复 → 422",
        client.post(
            "/api/ui-pipelines",
            json={**body, "id": "api_ui_bad_pd2",
                  "param_defs": [
                      {"name": "a", "default": None, "required": False, "description": ""},
                      {"name": "a", "default": None, "required": False, "description": ""},
                  ]},
        ).status_code == 422,
    )
    check(
        "未知字段（defualt 拼错）→ 422",
        client.post(
            "/api/ui-pipelines",
            json={**body, "id": "api_ui_bad_pd3",
                  "param_defs": [{"name": "a", "defualt": "x"}]},
        ).status_code == 422,
    )

    # 渲染预览：变量替换进脚本（不执行）
    r = client.post(
        "/api/ui-pipelines/render",
        json={
            "task_type": "python",
            "sql_text": script,
            "param_defs": defs,
            "var_overrides": {"region": "cn-south", "mandatory": "M9"},
        },
    )
    check("render python 200", r.status_code == 200, r.text[:200])
    payload = r.json()
    check(
        "渲染后脚本含覆盖值 + syntax_ok=true",
        payload.get("syntax_ok") is True
        and "cn-south" in payload.get("script", "")
        and "${" not in payload.get("script", ""),
        str(payload)[:200],
    )

    # 旧 procedure 行（只有 params_json，无 param_defs）→ 平铺参数仍作为变量声明
    from flowdeck.config import settings

    settings.datasources["api_ds_pd"] = "sqlite://"
    legacy = {
        "id": "api_ui_proc_legacy",
        "name": "旧存储过程",
        "task_type": "procedure",
        "sql_text": "dbo.usp_legacy",
        "params": {"p1": "${data_date}"},
        "datasource": "api_ds_pd",
        "enabled": True,
    }
    r = client.post("/api/ui-pipelines", json=legacy)
    check("旧 procedure 行（仅 params_json）创建 200", r.status_code == 200, r.text[:200])
    schema = client.get("/api/pipelines/api_ui_proc_legacy").json().get("params_schema", {})
    check(
        "旧平铺参数降级为参数定义（p1 进 params_schema）",
        "p1" in json.dumps(schema, ensure_ascii=False),
        json.dumps(schema, ensure_ascii=False)[:200],
    )
    r = client.post(
        "/api/ui-pipelines/preview",
        json={"task_type": "procedure", "sql_text": "dbo.usp_legacy",
              "params": {"p1": "${data_date}"}},
    )
    check("旧 procedure 预览 200（时间变量仍渲染）", r.status_code == 200, r.text[:160])
    client.delete("/api/ui-pipelines/api_ui_proc_legacy")

    client.delete("/api/ui-pipelines/api_ui_py_params")


def test_ui_http_tasks(client, base_url):
    print("== UI 任务：HTTP 请求（渲染/认证/校验/试跑） ==")

    # ---------------- 渲染预览（脱敏） ----------------
    spec = _http_request(
        f"{base_url}/echo",
        method="POST",
        query=[{"key": "d", "value": "${data_date}", "enabled": True}],
        headers=[
            {"key": "X-Custom", "value": "${data_date}", "enabled": True},
            {"key": "X-Secret", "value": "top-secret-value", "enabled": True, "secret": True},
        ],
        auth={"type": "credential"},
        body={"mode": "json", "json": '{"d": "${data_date}"}'},
        response={"truncate_kb": 16, "capture_headers": ["X-Verify-Header"], "store_body": "json"},
    )
    r = client.post(
        "/api/ui-pipelines/render",
        json={"task_type": "http", "request": spec, "credential": "verify_bearer",
              "var_overrides": {"data_date": "2026-10-01"}},
    )
    check("render http 200", r.status_code == 200, r.text[:200])
    rendered = r.json().get("request", {})
    check(
        "URL query 渲染变量（d=2026-10-01）",
        rendered.get("query", {}).get("d") == "2026-10-01",
        str(rendered.get("query")),
    )
    check(
        "请求头渲染变量（X-Custom）",
        rendered.get("headers", {}).get("X-Custom") == "2026-10-01",
        str(rendered.get("headers")),
    )
    check(
        "secret 请求头被脱敏为 ***",
        rendered.get("headers", {}).get("X-Secret") == "***",
        str(rendered.get("headers")),
    )
    check(
        "body JSON 渲染变量",
        "2026-10-01" in (rendered.get("body_text") or ""),
        str(rendered.get("body_text")),
    )
    check(
        "凭证密文不在渲染预览里（安全断言）",
        all(s not in r.text for s in VERIFY_SECRETS),
        r.text[:200],
    )

    # ---------------- 试跑：成功 + json_checks ----------------
    r = client.post("/api/ui-pipelines/http/test", json={"request": _http_request(f"{base_url}/ok")})
    body = r.json()
    check(
        "测试 /ok → ok:true + 200 + elapsed_ms 整数",
        r.status_code == 200 and body.get("ok") is True
        and body.get("status_code") == 200 and isinstance(body.get("elapsed_ms"), int),
        r.text[:200],
    )

    ok_spec = _http_request(
        f"{base_url}/ok",
        verify={"status_codes": "200-299",
                "json_checks": [{"path": "$.code", "op": "equals", "value": "0", "enabled": True},
                                {"path": "$.items[1]", "op": "gt", "value": "1", "enabled": True}]},
        response={"truncate_kb": 16, "capture_headers": ["X-Verify-Header", "x-not-there"], "store_body": "json"},
    )
    body = client.post("/api/ui-pipelines/http/test", json={"request": ok_spec}).json()
    checks = (body.get("output") or {}).get("verify", {}).get("checks", [])
    check(
        "json_checks 全部通过 → ok:true",
        body.get("ok") is True and all(c.get("passed") for c in checks) and len(checks) == 2,
        str(checks)[:200],
    )
    check(
        "capture_headers 白名单：命中回填 + 未命中不回填",
        (body.get("output") or {}).get("response_headers") == {"X-Verify-Header": "present"},
        str((body.get("output") or {}).get("response_headers")),
    )

    fail_spec = _http_request(
        f"{base_url}/ok",
        verify={"status_codes": "200-299",
                "json_checks": [{"path": "$.code", "op": "equals", "value": "9", "enabled": True}]},
    )
    body = client.post("/api/ui-pipelines/http/test", json={"request": fail_spec}).json()
    check(
        "json_checks 不命中 → ok:false 且 error 指明路径",
        body.get("ok") is False and "$.code" in (body.get("error") or ""),
        str(body.get("error"))[:200],
    )

    # 状态码不在范围（/500）→ ok:false + 中文可操作文案
    body = client.post("/api/ui-pipelines/http/test", json={"request": _http_request(f"{base_url}/500")}).json()
    check(
        "状态码 500 不在允许范围 → ok:false + 状态码文案",
        body.get("ok") is False and "状态码" in (body.get("error") or "")
        and body.get("status_code") == 500,
        str(body.get("error"))[:200],
    )

    # ---------------- 重定向开关 ----------------
    body = client.post(
        "/api/ui-pipelines/http/test",
        json={"request": _http_request(f"{base_url}/redirect")},
    ).json()
    check("跟随重定向 → 200", body.get("ok") is True and body.get("status_code") == 200,
          str(body)[:160])
    body = client.post(
        "/api/ui-pipelines/http/test",
        json={"request": _http_request(
            f"{base_url}/redirect",
            options={"timeout_seconds": 5, "verify_tls": True,
                     "follow_redirects": False, "max_redirects": 5},
        )},
    ).json()
    check(
        "关闭重定向 → 302 直出（未跟随）",
        body.get("ok") is False and body.get("status_code") == 302,
        str(body)[:160],
    )

    # ---------------- body 截断 ----------------
    body = client.post(
        "/api/ui-pipelines/http/test",
        json={"request": _http_request(
            f"{base_url}/big",
            response={"truncate_kb": 1, "capture_headers": [], "store_body": "json"},
        )},
    ).json()
    out = body.get("output") or {}
    check(
        "响应体超上限 → body_truncated=true 且 body_bytes 更大",
        out.get("body_truncated") is True and out.get("body_bytes", 0) > 1024,
        str({k: out.get(k) for k in ("body_truncated", "body_bytes")}),
    )

    # ---------------- 变量渲染进 query / header / body ----------------
    var_spec = _http_request(
        f"{base_url}/echo",
        method="POST",
        query=[{"key": "d", "value": "${data_date}", "enabled": True}],
        headers=[{"key": "X-Custom", "value": "v-${data_date}", "enabled": True}],
        body={"mode": "json", "json": '{"d": "${data_date}"}'},
    )
    before = len(_SERVER_RECEIVED)
    body = client.post(
        "/api/ui-pipelines/http/test",
        json={"request": var_spec, "var_overrides": {"data_date": "2026-09-30"}},
    ).json()
    rec = _SERVER_RECEIVED[-1]
    check(
        "变量渲染进 query/header/body 并被服务端收到",
        body.get("ok") is True
        and rec["query"].get("d") == "2026-09-30"
        and rec["headers"].get("X-Custom") == "v-2026-09-30"
        and json.loads(rec["body"]) == {"d": "2026-09-30"},
        str(rec)[:240],
    )
    check("渲染请求确实到达服务端（计数 +1）", len(_SERVER_RECEIVED) == before + 1)

    # ---------------- form / multipart / text 编码 ----------------
    form_spec = _http_request(
        f"{base_url}/echo",
        method="POST",
        body={"mode": "form",
              "form": [{"key": "a", "value": "${data_date}", "enabled": True},
                       {"key": "b", "value": "2", "enabled": True}]},
    )
    body = client.post("/api/ui-pipelines/http/test", json={"request": form_spec}).json()
    rec = _SERVER_RECEIVED[-1]
    check(
        "form 编码：application/x-www-form-urlencoded + 去重键累加",
        body.get("ok") is True
        and rec["headers"].get("Content-Type", "").startswith("application/x-www-form-urlencoded")
        and rec["body"].startswith("a=")
        and "b=2" in rec["body"],
        str(rec)[:240],
    )

    multipart_spec = _http_request(
        f"{base_url}/echo",
        method="POST",
        body={"mode": "multipart",
              "multipart": [{"key": "f", "value": "mv", "enabled": True}]},
    )
    body = client.post("/api/ui-pipelines/http/test", json={"request": multipart_spec}).json()
    rec = _SERVER_RECEIVED[-1]
    check(
        "multipart 编码：multipart/form-data + 字段名/值",
        body.get("ok") is True
        and rec["headers"].get("Content-Type", "").startswith("multipart/form-data")
        and 'name="f"' in rec["body"] and "mv" in rec["body"],
        str(rec)[:240],
    )

    text_spec = _http_request(
        f"{base_url}/echo",
        method="POST",
        body={"mode": "text", "text": "hello ${data_date}"},
    )
    body = client.post(
        "/api/ui-pipelines/http/test",
        json={"request": text_spec, "var_overrides": {"data_date": "2026-08-08"}},
    ).json()
    rec = _SERVER_RECEIVED[-1]
    check(
        "text 编码：默认 Content-Type text/plain + 渲染正文",
        body.get("ok") is True
        and rec["headers"].get("Content-Type", "").startswith("text/plain")
        and rec["body"] == "hello 2026-08-08",
        str(rec)[:240],
    )

    # ---------------- 认证：basic / bearer / api_key(header+query) ----------------
    basic_spec = _http_request(
        f"{base_url}/ok", auth={"type": "credential"}
    )
    body = client.post(
        "/api/ui-pipelines/http/test",
        json={"request": basic_spec, "credential": "verify_basic"},
    ).json()
    rec = _SERVER_RECEIVED[-1]
    check(
        "Basic 认证：Authorization: Basic ...",
        body.get("ok") is True and rec["headers"].get("Authorization", "").startswith("Basic "),
        str(rec["headers"].get("Authorization"))[:120],
    )
    check("basic 密文不出现在测试响应里", all(s not in json.dumps(body, ensure_ascii=False) for s in VERIFY_SECRETS))

    body = client.post(
        "/api/ui-pipelines/http/test",
        json={"request": _http_request(f"{base_url}/ok", auth={"type": "credential"}),
              "credential": "verify_bearer"},
    ).json()
    rec = _SERVER_RECEIVED[-1]
    check(
        "Bearer 认证：Authorization: Bearer <token>",
        body.get("ok") is True and rec["headers"].get("Authorization") == "Bearer tok-bearer-secret",
        str(rec["headers"].get("Authorization"))[:120],
    )
    check("bearer 密文不出现在测试响应里", all(s not in json.dumps(body, ensure_ascii=False) for s in VERIFY_SECRETS))

    body = client.post(
        "/api/ui-pipelines/http/test",
        json={"request": _http_request(f"{base_url}/ok", auth={"type": "credential"}),
              "credential": "verify_key_header"},
    ).json()
    rec = _SERVER_RECEIVED[-1]
    check(
        "api_key(header)：X-API-Key 头被服务端收到",
        body.get("ok") is True and rec["headers"].get("X-API-Key") == "key-header-secret",
        str(rec["headers"])[:200],
    )
    check("api_key(header) 密文不出现在测试响应里", all(s not in json.dumps(body, ensure_ascii=False) for s in VERIFY_SECRETS))

    body = client.post(
        "/api/ui-pipelines/http/test",
        json={"request": _http_request(f"{base_url}/ok", auth={"type": "credential"}),
              "credential": "verify_key_query"},
    ).json()
    rec = _SERVER_RECEIVED[-1]
    check(
        "api_key(query)：api_key 查询参数被服务端收到",
        body.get("ok") is True and rec["query"].get("api_key") == "key-query-secret",
        str(rec["query"])[:200],
    )
    check("api_key(query) 密文不出现在测试响应里", all(s not in json.dumps(body, ensure_ascii=False) for s in VERIFY_SECRETS))

    # ---------------- OAuth2：换 token 且第二次命中缓存 ----------------
    from flowdeck.tasks.http_executor import clear_token_cache

    clear_token_cache()
    token_hits_before = sum(1 for rec in _SERVER_RECEIVED if rec["path"] == "/token")
    oauth_spec = _http_request(f"{base_url}/ok", auth={"type": "credential"})
    r1 = client.post("/api/ui-pipelines/http/test", json={"request": oauth_spec, "credential": "verify_oauth"})
    rec1 = _SERVER_RECEIVED[-1]
    r2 = client.post("/api/ui-pipelines/http/test", json={"request": oauth_spec, "credential": "verify_oauth"})
    rec2 = _SERVER_RECEIVED[-1]
    token_hits_after = sum(1 for rec in _SERVER_RECEIVED if rec["path"] == "/token")
    check(
        "OAuth2 换 token → Bearer 生效",
        r1.json().get("ok") is True
        and rec1["headers"].get("Authorization") == "Bearer tok-oauth-verify"
        and rec2["headers"].get("Authorization") == "Bearer tok-oauth-verify",
        f"{rec1['headers'].get('Authorization')} / {rec2['headers'].get('Authorization')}",
    )
    check(
        "OAuth2 token 缓存命中（token 端点仅被调 1 次）",
        token_hits_after - token_hits_before == 1,
        f"{token_hits_after - token_hits_before}",
    )
    check("client_secret 不出现在测试响应里", all(s not in r1.text + r2.text for s in VERIFY_SECRETS))

    # ---------------- 超时与连接拒绝（中文转译） ----------------
    slow_spec = _http_request(
        f"{base_url}/slow?seconds=2",
        options={"timeout_seconds": 0.5, "verify_tls": True,
                 "follow_redirects": True, "max_redirects": 5},
    )
    body = client.post("/api/ui-pipelines/http/test", json={"request": slow_spec}).json()
    check(
        "请求超时 → ok:false + 中文超时文案",
        body.get("ok") is False and "超时" in (body.get("error") or ""),
        str(body.get("error"))[:200],
    )

    # 连接类错误的中文转译：直接喂 ConnectError（端口 9 在部分环境会被防火墙
    # 丢弃成超时而非拒绝，故不依赖真实网络行为，改为确定性单测转译分支）
    import httpx as _httpx

    from flowdeck.tasks.http_executor import _translate_http_error

    refused_msg = _translate_http_error(
        _httpx.ConnectError(
            "[WinError 10061] No connection could be made because the target "
            "machine actively refused it"
        ),
        2,
    )
    check(
        "连接被拒绝 → 中文可操作文案（ConnectError 转译分支）",
        "连接被拒绝" in refused_msg,
        refused_msg[:160],
    )
    dns_msg = _translate_http_error(
        _httpx.ConnectError("[Errno 11001] getaddrinfo failed"), 2
    )
    check(
        "DNS 解析失败 → 中文可操作文案（转译分支）",
        "无法解析主机名" in dns_msg,
        dns_msg[:160],
    )

    refused_spec = _http_request(
        "http://127.0.0.1:9/ok",
        options={"timeout_seconds": 2, "verify_tls": True,
                 "follow_redirects": True, "max_redirects": 5},
    )
    body = client.post("/api/ui-pipelines/http/test", json={"request": refused_spec}).json()
    check(
        "不可达地址 → ok:false + 中文可操作文案（连接或超时）",
        body.get("ok") is False
        and any(k in (body.get("error") or "") for k in ("连接", "超时")),
        str(body.get("error"))[:200],
    )

    # ---------------- verify_tls / 重定向配置真的落到 httpx.Client ----------------
    import flowdeck.tasks.http_executor as hx

    real_client = hx.httpx.Client
    captured: dict = {}

    def _capture_client(*args, **kwargs):
        captured.update(kwargs)
        return real_client(*args, **kwargs)

    hx.httpx.Client = _capture_client
    try:
        tls_spec = _http_request(
            f"{base_url}/ok",
            options={"timeout_seconds": 5, "verify_tls": False,
                     "follow_redirects": False, "max_redirects": 3},
        )
        client.post("/api/ui-pipelines/http/test", json={"request": tls_spec})
    finally:
        hx.httpx.Client = real_client
    check(
        "verify_tls=false / 重定向开关真正传给 httpx.Client（kwargs 断言）",
        captured.get("verify") is False
        and captured.get("follow_redirects") is False
        and captured.get("max_redirects") == 3,
        str(captured),
    )

    # ---------------- 创建校验矩阵（http） ----------------
    base = {"id": "api_ui_http_bad", "name": "坏 HTTP", "task_type": "http",
            "sql_text": "", "datasource": "", "request": _http_request(f"{base_url}/ok"),
            "enabled": True}
    check("http 带 datasource → 422",
          client.post("/api/ui-pipelines", json={**base, "datasource": "api_ds"}).status_code == 422)
    check("http 带 sql_text → 422",
          client.post("/api/ui-pipelines", json={**base, "sql_text": "SELECT 1"}).status_code == 422)
    check("http 带 params → 422",
          client.post("/api/ui-pipelines", json={**base, "params": {"a": "1"}}).status_code == 422)
    check("http 缺 request → 422",
          client.post("/api/ui-pipelines", json={**base, "request": None}).status_code == 422)
    check("http 认证=credential 但未选凭证 → 422",
          client.post("/api/ui-pipelines",
                      json={**base, "request": _http_request(f"{base_url}/ok", auth={"type": "credential"})}
                      ).status_code == 422)
    check("http 凭证未定义 → 422",
          client.post("/api/ui-pipelines",
                      json={**base, "credential": "nope",
                            "request": _http_request(f"{base_url}/ok", auth={"type": "credential"})}
                      ).status_code == 422)
    check("http 认证=none 却带凭证 → 422",
          client.post("/api/ui-pipelines", json={**base, "credential": "verify_bearer"}).status_code == 422)
    check("http URL 无协议头 → 422",
          client.post("/api/ui-pipelines",
                      json={**base, "request": _http_request("127.0.0.1/ok")}
                      ).status_code == 422)
    check("http 状态码范围非法 → 422",
          client.post("/api/ui-pipelines",
                      json={**base, "request": _http_request(
                          f"{base_url}/ok",
                          verify={"status_codes": "abc", "json_checks": []})}
                      ).status_code == 422)
    check("http body JSON 非法 → 422（中文）",
          client.post("/api/ui-pipelines",
                      json={**base, "request": _http_request(
                          f"{base_url}/echo", method="POST",
                          body={"mode": "json", "json": "{not json}"})}
                      ).status_code == 422)

    # ---------------- 正式执行（与试跑同一条转链） ----------------
    live = {**base, "id": "api_ui_http_live", "name": "HTTP 正式",
            "request": _http_request(
                f"{base_url}/ok",
                verify={"status_codes": "200-299",
                        "json_checks": [{"path": "$.code", "op": "equals", "value": "0", "enabled": True}]},
                response={"truncate_kb": 16, "capture_headers": ["X-Verify-Header"], "store_body": "json"},
            )}
    r = client.post("/api/ui-pipelines", json=live)
    check("创建 HTTP 任务 200 且已注册", r.status_code == 200 and r.json().get("registered") is True, r.text[:200])
    r = client.post("/api/pipelines/api_ui_http_live/run", json={})
    run_id = r.json().get("run_id")
    run = wait_status(client, run_id, {"succeeded", "failed"})
    out = client.get(f"/api/runs/{run_id}/data/api_ui_http_live").json()
    check(
        "HTTP 正式运行成功 + 输出含状态码/耗时/响应头",
        run.get("status") == "succeeded"
        and out.get("status_code") == 200
        and isinstance(out.get("elapsed_ms"), int)
        and out.get("response_headers", {}).get("X-Verify-Header") == "present",
        str(out)[:240],
    )

    fail_live = {**live, "id": "api_ui_http_fail", "name": "HTTP 失败",
                 "request": _http_request(f"{base_url}/500")}
    r = client.post("/api/ui-pipelines", json=fail_live)
    run_id = client.post("/api/pipelines/api_ui_http_fail/run", json={}).json().get("run_id")
    run = wait_status(client, run_id, {"succeeded", "failed"})
    check(
        "HTTP 判定不通过 → run FAILED 且 error 指明状态码",
        run.get("status") == "failed" and "状态码" in (run.get("error") or ""),
        str(run.get("error"))[:200],
    )

    # 停用后 backfill 守卫（http 允许补数，但禁用态拒绝）
    client.put("/api/ui-pipelines/api_ui_http_live",
               json={**{k: v for k, v in live.items() if k != "id"}, "enabled": False})
    r = client.post("/api/ui-pipelines/api_ui_http_live/backfill",
                    json={"start_date": "2026-10-01", "end_date": "2026-10-01"})
    check("禁用 HTTP 任务 backfill → 422", r.status_code == 422, r.text[:160])
    client.put("/api/ui-pipelines/api_ui_http_live",
               json={**{k: v for k, v in live.items() if k != "id"}, "enabled": True})
    r = client.post("/api/ui-pipelines/api_ui_http_live/backfill",
                    json={"start_date": "2026-10-02", "end_date": "2026-10-01"})
    check(
        "HTTP 任务 backfill 通过类型守卫（走到区间校验 422，非「类型无效」）",
        r.status_code == 422 and "类型" not in r.text and "end_date" in r.text,
        r.text[:200],
    )

    client.delete("/api/ui-pipelines/api_ui_http_live")
    client.delete("/api/ui-pipelines/api_ui_http_fail")


def test_ui_python_tasks(client):
    print("== UI 任务：Python 脚本（语法/运行期错误/参数/结果落盘） ==")
    script = (
        "logger.info('start')\n"
        "logger.warning('warn-line')\n"
        "result = {'d': '${data_date}', 'n': 1 + 1}\n"
    )
    body = {
        "id": "api_ui_py_live",
        "name": "Python 正式",
        "task_type": "python",
        "sql_text": script,
        "datasource": "",
        "cron": None,
        "enabled": True,
    }
    r = client.post("/api/ui-pipelines", json=body)
    check("创建 python 任务 200 且已注册", r.status_code == 200 and r.json().get("registered") is True, r.text[:200])

    r = client.post("/api/pipelines/api_ui_py_live/run", json={})
    run_id = r.json().get("run_id")
    run = wait_status(client, run_id, {"succeeded", "failed"})
    out = client.get(f"/api/runs/{run_id}/data/api_ui_py_live").json()
    check(
        "python 运行成功 + result 落盘（n=2 且 data_date 已渲染）",
        run.get("status") == "succeeded"
        and out.get("result", {}).get("n") == 2
        and re.match(r"\d{4}-\d{2}-\d{2}", out.get("result", {}).get("d", "")) is not None,
        str(out)[:240],
    )
    check(
        "logging 注入生效（logs 回显 INFO/WARNING）",
        any("INFO start" in line for line in out.get("logs", []))
        and any("WARNING warn-line" in line for line in out.get("logs", [])),
        str(out.get("logs"))[:200],
    )

    # 语法错误 → 创建 422 且带行号
    bad_syntax = {**body, "id": "api_ui_py_syntax", "sql_text": "x = 1\ny = (2\n"}
    r = client.post("/api/ui-pipelines", json=bad_syntax)
    check(
        "语法错误 → 创建 422 且带行号",
        r.status_code == 422 and "第" in r.text and "行" in r.text,
        r.text[:200],
    )

    # 运行期异常 → run FAILED；错误里含裁剪后的脚本行号与原文（框架沿用
    # 平台既有 traceback 落错误格式，可读摘要「第 N 行: 类型: 消息」已在内）
    runtime_body = {**body, "id": "api_ui_py_runtime", "sql_text": "a = 1\nb = a / 0\n"}
    r = client.post("/api/ui-pipelines", json=runtime_body)
    check("运行期异常脚本创建 200（注册期语法通过）", r.status_code == 200, r.text[:200])
    run_id = client.post("/api/pipelines/api_ui_py_runtime/run", json={}).json().get("run_id")
    run = wait_status(client, run_id, {"succeeded", "failed"})
    err = run.get("error") or ""
    check(
        "运行期异常 → run FAILED + 「第 2 行: ZeroDivisionError」",
        run.get("status") == "failed" and "第 2 行" in err and "ZeroDivisionError" in err,
        err[:200],
    )
    check(
        "错误含裁剪后的脚本行原文（b = a / 0，而非框架内部代码行）",
        "b = a / 0" in err,
        err[:200],
    )

    # 测试端点：回显日志 + result
    r = client.post(
        "/api/ui-pipelines/python/test",
        json={"script": "logger.info('t1')\nresult = {'ok': True}\n"},
    )
    body = r.json()
    check(
        "/python/test → ok:true + result + 回显日志",
        r.status_code == 200 and body.get("ok") is True
        and body.get("result") == {"ok": True}
        and any("INFO t1" in line for line in body.get("logs", [])),
        r.text[:200],
    )

    # 测试端点：运行期异常也 200 + ok:false
    body = client.post(
        "/api/ui-pipelines/python/test",
        json={"script": "raise ValueError('boom')"},
    ).json()
    check(
        "/python/test 运行期异常 → 200 + ok:false + 第 1 行",
        body.get("ok") is False and "第 1 行" in (body.get("error") or "")
        and "ValueError" in (body.get("error") or ""),
        str(body.get("error"))[:200],
    )

    # 测试端点：变量渲染（var_overrides 生效，rendered_script 回显）
    defs = [{"name": "who", "default": "world", "required": False, "description": ""}]
    r = client.post(
        "/api/ui-pipelines/python/test",
        json={"script": "result = 'hi ${who}'\n", "param_defs": defs,
              "var_overrides": {"who": "flowdeck"}},
    )
    body = r.json()
    check(
        "/python/test 变量渲染生效（result=hi flowdeck + rendered_script 回显）",
        body.get("ok") is True and body.get("result") == "hi flowdeck"
        and "hi flowdeck" in (body.get("rendered_script") or ""),
        r.text[:200],
    )

    # 未设置 result：测试端点不算失败（result 为空）；正式运行落盘带 note 提示
    body = client.post(
        "/api/ui-pipelines/python/test", json={"script": "x = 1\n"}
    ).json()
    check(
        "/python/test 未设置 result → ok:true + result 为空",
        body.get("ok") is True and body.get("result") is None,
        str(body)[:200],
    )

    noresult = {
        "id": "api_ui_py_noresult",
        "name": "无 result 脚本",
        "task_type": "python",
        "sql_text": "x = 1\n",
        "datasource": "",
        "cron": None,
        "enabled": True,
    }
    r = client.post("/api/ui-pipelines", json=noresult)
    check("无 result 脚本创建 200", r.status_code == 200, r.text[:200])
    run_id = client.post("/api/pipelines/api_ui_py_noresult/run", json={}).json().get("run_id")
    run = wait_status(client, run_id, {"succeeded", "failed"})
    out = client.get(f"/api/runs/{run_id}/data/api_ui_py_noresult").json()
    check(
        "未设置 result → run 成功 + 落盘 note 提示（不算失败）",
        run.get("status") == "succeeded"
        and out.get("result") is None
        and "result" in (out.get("note") or ""),
        str(out)[:200],
    )
    client.delete("/api/ui-pipelines/api_ui_py_noresult")

    # render python：syntax_ok + 脚本渲染
    r = client.post(
        "/api/ui-pipelines/render",
        json={"task_type": "python", "sql_text": "result = '${data_date}'\n"},
    )
    body = r.json()
    check(
        "render python → syntax_ok=true + 脚本渲染",
        r.status_code == 200 and body.get("syntax_ok") is True
        and re.search(r"result = '\d{4}-\d{2}-\d{2}'", body.get("script", "")),
        r.text[:200],
    )

    # 超时早退（直调执行器，避免等 10s 端点超时）
    from flowdeck.tasks.python_executor import test_python_script

    res = test_python_script("import time\ntime.sleep(3)\nresult = 1\n", {},
                            "verify", None, timeout=0.5)
    check(
        "测试脚本超时 → ok:false 且立即返回（早退，未等满 3s）",
        res.get("ok") is False and "未结束" in (res.get("error") or "")
        and res.get("elapsed_ms", 9999) < 1500,
        str({k: res.get(k) for k in ("ok", "elapsed_ms", "error")})[:200],
    )

    # python 停用后 backfill 守卫
    client.put(
        "/api/ui-pipelines/api_ui_py_live",
        json={
            "name": "Python 正式",
            "task_type": "python",
            "sql_text": script,
            "datasource": "",
            "cron": None,
            "enabled": False,
        },
    )
    r = client.post("/api/ui-pipelines/api_ui_py_live/backfill",
                    json={"start_date": "2026-10-01", "end_date": "2026-10-01"})
    check("禁用 Python 任务 backfill → 422", r.status_code == 422, r.text[:160])

    client.delete("/api/ui-pipelines/api_ui_py_live")
    client.delete("/api/ui-pipelines/api_ui_py_runtime")


def test_ui_param_extract(client):
    """/params/extract：按用声明（AST / ${var} 正则），只解析不执行。"""
    print("== UI 任务：参数提取（AST 按用声明 + ${var} 正则） ==")

    def extract(task_type, sql_text="", request=None, extra_texts=None):
        return client.post(
            "/api/ui-pipelines/params/extract",
            json={"task_type": task_type, "sql_text": sql_text,
                  "request": request, "extra_texts": extra_texts},
        )

    # python：直接下标必填 / get 选填+默认值 / 动态键 unresolved / 重新赋值
    script = (
        "a = params['city']\n"
        "b = params.get('limit', 50)\n"
        "c = params.get('mode')\n"
        "d = params.get('ratio', 0.5)\n"
        "e = params.get('flag', default=True)\n"
        "f = params.get('tbl_' + suffix)\n"
        "g = params['row']\n"
    )
    r = extract("python", sql_text=script)
    body = r.json()
    names = {p["name"]: p for p in body["params"]}
    check("python 提取 200 且 6 个参数齐（动态键除外）",
          r.status_code == 200 and set(names) == {"city", "limit", "mode", "ratio", "flag", "row"},
          r.text[:300])
    check("直接下标 → 必填（city/row）且带行号",
          names["city"]["required"] is True and names["row"]["required"] is True
          and names["city"]["line"] == 1,
          str(names.get("city")))
    check("get(字面量) → 选填+默认值（limit=50 / ratio=0.5 / flag=True）",
          names["limit"]["required"] is False and names["limit"]["default"] == "50"
          and names["ratio"]["default"] == "0.5" and names["flag"]["default"] == "True",
          str(names.get("limit")))
    check("get 无默认 → 选填无默认（mode）",
          names["mode"]["required"] is False and names["mode"]["default"] == "",
          str(names.get("mode")))
    check("动态键 → unresolved 如实标注", len(body["unresolved"]) == 1, str(body["unresolved"]))
    check("未重新赋值 → reassigned=false", body["reassigned"] is False)

    r = extract("python", sql_text="params = {}\nparams['x']\n")
    body = r.json()
    check("重新赋值 → reassigned=true（结果不可信需人工核对）",
          body["reassigned"] is True and [p["name"] for p in body["params"]] == ["x"],
          str(body)[:200])

    # 同名合并：下标必填语义优先，默认值取最后一次
    r = extract("python", sql_text="a = params['x']\nb = params.get('x', 'dft')\n")
    p = r.json()["params"][0]
    check("同名参数合并：必填语义优先且保留默认值",
          p["required"] is True and p["default"] == "dft", str(p))

    # 语法错 → syntax_ok=false 而非 422
    r = extract("python", sql_text="x = (1\n")
    body = r.json()
    check("python 语法错 → 200 + syntax_ok=false + 行号提示",
          r.status_code == 200 and body["syntax_ok"] is False
          and "第 1 行" in (body["syntax_error"] or ""), r.text[:200])

    # sql：${var} 提取，内置变量不算
    r = extract("sql", sql_text="SELECT * FROM t WHERE d='${data_date}' AND c='${city}'")
    body = r.json()
    check("sql 提取：内置 data_date 不算参数，city 建议必填无默认",
          [p["name"] for p in body["params"]] == ["city"]
          and body["params"][0]["required"] is True and body["params"][0]["default"] == ""
          and body["params"][0]["line"] is None, r.text[:200])

    # procedure：主体 + extra_texts 一起提
    r = extract("procedure", sql_text="dbo.usp_x",
                extra_texts=["${region}", "${region}", "${data_date}"])
    body = r.json()
    check("procedure 提取：extra_texts 参与且去重",
          [p["name"] for p in body["params"]] == ["region"], r.text[:200])

    # http：url + headers value + body.json
    req = {
        "version": 1, "method": "GET", "url": "https://e.api/${sku}",
        "query": [], "headers": [{"key": "X-T", "value": "t-${token}", "enabled": True, "secret": False}],
        "auth": {"type": "none"},
        "body": {"mode": "json", "json": "{\"d\": \"${data_date}\"}", "form": [],
                 "multipart": [], "text": "", "content_type": None},
    }
    r = extract("http", request=req)
    body = r.json()
    check("http 提取：url/header/body 三处 ${var}，内置除外",
          [p["name"] for p in body["params"]] == ["sku", "token"], r.text[:200])

    # 未知类型 → 422
    check("未知任务类型 → 422", extract("shell").status_code == 422)

    # 空主体 → 空建议
    r = extract("python", sql_text="result = 1\n")
    body = r.json()
    check("无参数引用 → 空建议列表", body["params"] == [] and body["unresolved"] == [], r.text[:160])


def test_ui_pipelines(client):
    print("== UI 任务：CRUD / 预览 / 校验 / 热注册 ==")
    from flowdeck.config import settings

    settings.datasources["api_ds"] = "mssql://verify/api-ds"
    settings.datasources["api_ds_odbc"] = (
        "DRIVER={ODBC Driver 17 for SQL Server};SERVER=127.0.0.1;DATABASE=x"
    )
    settings.datasources["api_ds_mysql"] = (
        "mysql+pymysql://u:p@127.0.0.1:3306/x?charset=utf8mb4"
    )
    settings.datasources["api_ds_pg"] = "postgresql+psycopg://u:p@127.0.0.1:5432/x"
    settings.datasources["api_ds_pg2"] = "postgresql+psycopg2://u:p@127.0.0.1:5432/x"
    settings.datasources["api_ds_mc"] = "mysql+mysqlconnector://u:p@127.0.0.1:3306/x"

    r = client.get("/api/ui-pipelines/datasources")
    body = r.json()
    by_name = {d["name"]: d for d in body.get("datasources", [])}
    check("GET datasources 200 且为对象数组（6 个测试源齐）",
          r.status_code == 200
          and {"api_ds", "api_ds_odbc", "api_ds_mysql", "api_ds_pg",
               "api_ds_pg2", "api_ds_mc"} <= set(by_name),
          r.text[:200])
    check("mssql 假 URL → kind=mssql、driver 为 None",
          by_name["api_ds"]["kind"] == "mssql"
          and by_name["api_ds"]["driver"] is None
          and by_name["api_ds"]["driver_installed"] in (None, False),
          str(by_name["api_ds"]))
    check("ODBC 串 DRIVER={大括号} 解析出驱动名",
          by_name["api_ds_odbc"]["kind"] == "mssql"
          and by_name["api_ds_odbc"]["driver"] == "ODBC Driver 17 for SQL Server",
          str(by_name["api_ds_odbc"]))
    check("mssql driver_installed 对照本机驱动为 bool",
          isinstance(by_name["api_ds_odbc"]["driver_installed"], bool),
          str(by_name["api_ds_odbc"]))
    check("mssql install_hint 与 pyodbc 可用性自洽（缺 pyodbc → 给 extras 提示）",
          (by_name["api_ds_odbc"]["install_hint"] in
           (None, 'pip install "flowdeck[mssql]"'))
          and (by_name["api_ds_odbc"]["install_hint"] is None
               or by_name["api_ds_odbc"]["driver_installed"] is False),
          str(by_name["api_ds_odbc"]))
    check("mysql URL → kind=mysql/PyMySQL/install_hint",
          by_name["api_ds_mysql"]["kind"] == "mysql"
          and by_name["api_ds_mysql"]["driver"] == "PyMySQL"
          and "flowdeck[mysql]" in (by_name["api_ds_mysql"]["install_hint"] or ""),
          str(by_name["api_ds_mysql"]))
    check("pg URL → kind=postgres/psycopg 3/install_hint",
          by_name["api_ds_pg"]["kind"] == "postgres"
          and by_name["api_ds_pg"]["driver"] == "psycopg 3"
          and "flowdeck[postgres]" in (by_name["api_ds_pg"]["install_hint"] or ""),
          str(by_name["api_ds_pg"]))
    check("pg psycopg2 URL → kind=postgres/驱动展示 psycopg2（drivername 精确，不偷换）",
          by_name["api_ds_pg2"]["kind"] == "postgres"
          and by_name["api_ds_pg2"]["driver"] == "psycopg2"
          and isinstance(by_name["api_ds_pg2"]["driver_installed"], bool),
          str(by_name["api_ds_pg2"]))
    check("mysql 变体 URL → kind=sqlalchemy（fallthrough 通用方言路径）",
          by_name["api_ds_mc"]["kind"] == "sqlalchemy"
          and by_name["api_ds_mc"]["driver"] == "mysql+mysqlconnector"
          and isinstance(by_name["api_ds_mc"]["driver_installed"], bool),
          str(by_name["api_ds_mc"]))
    check("mysql/pg driver_installed 为 bool（pip 驱动 find_spec 判定）",
          isinstance(by_name["api_ds_mysql"]["driver_installed"], bool)
          and isinstance(by_name["api_ds_pg"]["driver_installed"], bool),
          str([by_name["api_ds_mysql"]["driver_installed"],
               by_name["api_ds_pg"]["driver_installed"]]))

    # ---- 数据源模板（type 填信息）与逃生口校验 ----
    from pydantic import ValidationError

    from flowdeck.config import DatasourceSpec, Settings
    from flowdeck.tasks.sql_executor import (
        build_conn_str,
        datasource_driver_info,
        datasource_kind,
        resolve_conn_str,
        sqlalchemy_dialect_installed,
    )

    spec = DatasourceSpec(
        type="mssql", host="10.0.0.1", database="R", username="u", password="p;a"
    )
    check("mssql 模板 → ODBC 串（PWD {} 包裹防特殊字符 + 默认驱动 17）",
          build_conn_str(spec)
          == "DRIVER={ODBC Driver 17 for SQL Server};SERVER=10.0.0.1;DATABASE=R;"
             "UID=u;PWD={p;a};Connection Timeout=30",
          build_conn_str(spec))
    check("mysql 模板（无凭证）→ URL 默认端口 + charset",
          resolve_conn_str(DatasourceSpec(type="mysql", host="h", database="d"))
          == "mysql+pymysql://h:3306/d?charset=utf8mb4",
          resolve_conn_str(DatasourceSpec(type="mysql", host="h", database="d")))
    check("pg 模板 → postgresql+psycopg URL 默认端口 5432",
          resolve_conn_str(DatasourceSpec(type="postgres", host="h", database="d"))
          .startswith("postgresql+psycopg://h:5432/d"),
          resolve_conn_str(DatasourceSpec(type="postgres", host="h", database="d")))
    try:
        DatasourceSpec(type="mysql", host="h", database="d", passwd="x")
        unknown_rejected = False
    except ValidationError:
        unknown_rejected = True
    check("模板未知字段拒绝（防 passwd 拼错静默失效）", unknown_rejected)
    try:
        DatasourceSpec(type="oracle", host="h", database="d")
        bad_type_rejected = False
    except ValidationError:
        bad_type_rejected = True
    check("模板 type 白名单（mssql/mysql/postgres）", bad_type_rejected)
    # URL scheme 不做白名单：支持面由已安装方言包决定（运行时探测），启动期只校验结构
    check("逃生口未知 scheme 启动期放行（方言包运行时判定）",
          Settings(datasources={"新库": "foo://x"}) is not None)
    check("未知 scheme → kind=sqlalchemy + 方言探测 False（foo 未装）",
          datasource_kind("foo://x") == "sqlalchemy"
          and datasource_driver_info("foo://x") == ("sqlalchemy", "foo")
          and sqlalchemy_dialect_installed("foo://x") is False)
    check("内置方言探测 True（sqlite 无需第三方包）",
          sqlalchemy_dialect_installed("sqlite://") is True)
    try:
        Settings(datasources={"坏源": "not-a-conn-str"})
        garbage_rejected = False
    except ValidationError:
        garbage_rejected = True
    check("逃生口乱串（非 URL 非 ODBC）启动期拒绝", garbage_rejected)

    # ---- drivername 精确路由（三条执行路径分派）----
    check("drivername 路由：5 种直连 + mssql 系 + 其余 fallthrough 通用路径",
          datasource_kind("mysql://h/d") == "mysql"
          and datasource_kind("mysql+pymysql://h/d") == "mysql"
          and datasource_kind("postgresql://h/d") == "postgres"
          and datasource_kind("postgresql+psycopg://h/d") == "postgres"
          and datasource_kind("postgresql+psycopg2://h/d") == "postgres"
          and datasource_kind("postgresql+asyncpg://h/d") == "sqlalchemy"
          and datasource_kind("mssql+pyodbc://h/d") == "mssql"
          and datasource_kind("DRIVER={X};SERVER=a") == "mssql"
          and datasource_kind("sqlite://") == "sqlalchemy",
          str([datasource_kind(x) for x in
               ("mysql://h/d", "postgresql+psycopg2://h/d",
                "postgresql+asyncpg://h/d", "DRIVER={X};SERVER=a")]))
    check("驱动展示名 drivername 精确（不偷换用户声明的驱动）",
          datasource_driver_info("mysql://h/d") == ("mysql", "PyMySQL")
          and datasource_driver_info("postgresql+psycopg2://h/d")
          == ("postgres", "psycopg2")
          and datasource_driver_info("postgresql+asyncpg://h/d")[0] == "sqlalchemy")

    # psycopg2 URL 未装驱动 → 精确提示 psycopg2-binary（不误导 flowdeck[postgres]）
    import importlib.util as _ilu

    from flowdeck.tasks.sql_executor import (
        _dispose_all_engines,
        _engine_cache,
        _execute_pep249,
        _get_engine,
    )

    if _ilu.find_spec("psycopg2") is None:
        try:
            _execute_pep249(
                "postgres", "postgresql+psycopg2://u@h/d", "sql", "SELECT 1"
            )
            psycopg2_hint_ok = False
        except RuntimeError as e:
            psycopg2_hint_ok = "psycopg2-binary" in str(e)
    else:
        psycopg2_hint_ok = True  # 本机已装 psycopg2 时跳过该项
    check("psycopg2 URL 未装驱动 → 提示 psycopg2-binary（精确不误导 extras）",
          psycopg2_hint_ok)

    # 通用路径 engine 缓存复用（同 URL 同对象）+ dispose 清空
    _engine_cache.clear()
    _eng1 = _get_engine("sqlite://")
    _eng2 = _get_engine("sqlite://")
    engine_cached = _eng1 is _eng2 and "sqlite://" in _engine_cache
    _dispose_all_engines()
    check("通用路径 engine 缓存复用 + pool_pre_ping + dispose 清空",
          engine_cached and not _engine_cache)

    # ---- 连通性测试端点（与执行路径同一连接函数和转译链）----
    r = client.post("/api/ui-pipelines/datasources/__no_such__/test")
    check("test 未定义数据源 → 404", r.status_code == 404, r.text[:120])

    settings.datasources["api_ds_sqlite"] = "sqlite://"  # sqlalchemy 路径必可用
    settings.datasources["api_ds_foo"] = "foo://x"       # 方言未装 → 转译提示
    r = client.post("/api/ui-pipelines/datasources/api_ds_sqlite/test")
    body = r.json()
    check("test sqlite → ok:true + elapsed_ms 为整数",
          r.status_code == 200 and body.get("ok") is True
          and isinstance(body.get("elapsed_ms"), int), r.text[:160])
    r = client.post("/api/ui-pipelines/datasources/api_ds_foo/test")
    body = r.json()
    check("test 未装方言 → 200 + ok:false + 中文转译（测试失败不是 5xx）",
          r.status_code == 200 and body.get("ok") is False
          and "方言未安装" in (body.get("error") or ""), r.text[:200])

    # 预览渲染（不连库）
    r = client.post("/api/ui-pipelines/preview",
                    json={"task_type": "sql", "sql_text": "SELECT '${data_date}'"})
    check("preview 200", r.status_code == 200, r.text[:160])
    check("preview 渲染出 T-1 日期且无残留占位符",
          "${" not in r.json().get("script", "")
          and re.search(r"SELECT '\d{4}-\d{2}-\d{2}'", r.json().get("script", "")),
          r.text[:160])
    r = client.post("/api/ui-pipelines/preview", json={"task_type": "sql", "sql_text": "${nope}"})
    check("preview 未知变量 422", r.status_code == 422, r.text[:160])

    body = {
        "id": "api_ui_task",
        "name": "API 界面任务",
        "task_type": "sql",
        "sql_text": "UPDATE t SET x = 1 WHERE d = '${data_date}'",
        "datasource": "api_ds",
        "cron": "0 7 * * *",
        "enabled": True,
    }
    r = client.post("/api/ui-pipelines", json=body)
    check("create 200", r.status_code == 200, r.text[:200])
    check("create 返回 registered=true", r.json().get("registered") is True, r.text[:200])
    check("create 后定时 job 已注册（热注册）",
          any(j.id == "api_ui_task__api_ui_task_trigger" for j in orchestrator.scheduler.get_jobs()),
          str([j.id for j in orchestrator.scheduler.get_jobs() if j.id.startswith("api_ui")]))

    r = client.get("/api/ui-pipelines")
    row = next((i for i in r.json().get("items", []) if i["id"] == "api_ui_task"), None)
    check("list 含新任务且字段齐全",
          row is not None
          and {"id", "name", "task_type", "sql_text", "datasource", "cron",
               "enabled", "updated_at", "registered"} <= set(row),
          str(row)[:220])
    check("UI 任务同时出现在通用 pipelines 列表",
          any(p["id"] == "api_ui_task" for p in client.get("/api/pipelines").json()["pipelines"]))

    # 业务校验分支
    check("create 未知数据源 422",
          client.post("/api/ui-pipelines", json={**body, "id": "api_ui_bad1", "datasource": "nope"}).status_code == 422)
    check("create 非法 cron 422",
          client.post("/api/ui-pipelines", json={**body, "id": "api_ui_bad2", "cron": "not a cron"}).status_code == 422)
    check("create 非法 id 422",
          client.post("/api/ui-pipelines", json={**body, "id": "1bad"}).status_code == 422)
    check("create __ 前缀 id 422（系统保留）",
          client.post("/api/ui-pipelines", json={**body, "id": "__reserved"}).status_code == 422)
    check("create 空 sql 422",
          client.post("/api/ui-pipelines", json={**body, "id": "api_ui_bad3", "sql_text": "  "}).status_code == 422)
    check("create 重复 id 422", client.post("/api/ui-pipelines", json=body).status_code == 422)
    check("create 与代码 pipeline 冲突 422",
          client.post("/api/ui-pipelines", json={**body, "id": "cron_seconds"}).status_code == 422)

    # 更新 → 热重建（cron 撤销）
    r = client.put("/api/ui-pipelines/api_ui_task",
                   json={**body, "id": None, "name": "改名任务", "cron": None})
    check("update 200 且改名", r.status_code == 200 and r.json()["name"] == "改名任务", r.text[:200])
    check("update 后 cron job 已撤销",
          not any(j.id.startswith("api_ui_task__") for j in orchestrator.scheduler.get_jobs()),
          str([j.id for j in orchestrator.scheduler.get_jobs() if j.id.startswith("api_ui")]))

    # 补数校验分支（不实际执行，避免连接假数据源）
    r = client.post("/api/ui-pipelines/api_ui_task/backfill",
                    json={"start_date": "2026-10-02", "end_date": "2026-10-01"})
    check("backfill 区间倒置 422", r.status_code == 422, r.text[:160])
    r = client.post("/api/ui-pipelines/api_ui_task/backfill",
                    json={"start_date": "2026-01-01", "end_date": "2026-06-01"})
    check("backfill 超 90 天上限 422", r.status_code == 422, r.text[:160])
    r = client.post("/api/ui-pipelines/nope/backfill",
                    json={"start_date": "2026-10-01", "end_date": "2026-10-01"})
    check("backfill 未知任务 404", r.status_code == 404, r.text[:160])

    # 停用 → registered=false → backfill 422
    r = client.put("/api/ui-pipelines/api_ui_task",
                   json={**body, "id": None, "name": "改名任务", "cron": None, "enabled": False})
    check("update 停用后 registered=false", r.status_code == 200 and r.json().get("registered") is False, r.text[:200])
    r = client.post("/api/ui-pipelines/api_ui_task/backfill",
                    json={"start_date": "2026-10-01", "end_date": "2026-10-01"})
    check("停用任务 backfill 422", r.status_code == 422, r.text[:160])

    # 删除 → DB 与调度器同步移除
    check("delete 未知任务 404", client.delete("/api/ui-pipelines/nope").status_code == 404)
    r = client.delete("/api/ui-pipelines/api_ui_task")
    check("delete 200", r.status_code == 200, r.text[:120])
    check("delete 后 list 移除且通用 pipelines 同步移除",
          all(i["id"] != "api_ui_task" for i in client.get("/api/ui-pipelines").json()["items"])
          and not any(p["id"] == "api_ui_task" for p in client.get("/api/pipelines").json()["pipelines"]))


def test_schedule_exceptions(client):
    print("== 停机日历：CRUD / 校验 / 定时拦截 ==")
    from datetime import date

    today = date.today().strftime("%Y-%m-%d")
    payload = {
        "start_date": today,
        "end_date": today,
        "reason": "verify_downtime",
        "scope": "all",
    }
    r = client.post("/api/schedule-exceptions", json=payload)
    check("create 单日 200", r.status_code == 200, r.text[:160])
    created = r.json()
    check("create 返回字段",
          {"id", "start_date", "end_date", "reason", "scope", "pipeline_ids"} <= set(created),
          str(created))
    exc_id = created.get("id")

    check("list 含新记录",
          any(i["id"] == exc_id for i in client.get("/api/schedule-exceptions").json()["items"]))

    r = client.post("/api/schedule-exceptions",
                    json={**payload, "start_date": "2026-10-02", "end_date": "2026-10-01"})
    check("区间倒置 422", r.status_code == 422, r.text[:120])
    r = client.post("/api/schedule-exceptions", json={**payload, "start_date": "bad"})
    check("非法日期 422", r.status_code == 422, f"got {r.status_code}")
    r = client.post("/api/schedule-exceptions", json={**payload, "scope": "selected"})
    check("selected 无任务列表 422", r.status_code == 422, r.text[:120])
    r = client.post("/api/schedule-exceptions",
                    json={**payload, "scope": "selected", "pipeline_ids": ["cron_seconds"]})
    check("selected 带任务列表 200", r.status_code == 200, r.text[:120])
    client.delete(f"/api/schedule-exceptions/{r.json()['id']}")

    def succeeded_count():
        return client.get(
            "/api/runs", params={"pipeline_id": "cron_seconds", "status": "succeeded", "page_size": 1}
        ).json()["total"]

    # 定时拦截：scope=all 命中当天 → 每秒触发的 cron_seconds 产生 SKIPPED（error 含原因）
    time.sleep(2.5)
    r = client.get("/api/runs",
                   params={"pipeline_id": "cron_seconds", "status": "skipped", "page_size": 50})
    downtime_skipped = [i for i in r.json()["items"]
                        if "downtime calendar: verify_downtime" in (i.get("error") or "")]
    check("停机日内定时触发 SKIPPED（error 注明原因）",
          len(downtime_skipped) >= 1, f"total={r.json()['total']}")

    # 手动运行不受停机日影响
    r = client.post("/api/pipelines/manual_params/run", json={})
    manual = wait_status(client, r.json()["run_id"], {"succeeded", "failed"})
    check("手动运行不受停机日影响", manual.get("status") == "succeeded", str(manual.get("status")))

    # 删除后定时恢复（每秒触发的 succeeded 数量回增）
    check("delete 未知 404", client.delete("/api/schedule-exceptions/999999").status_code == 404)
    check("delete 200", client.delete(f"/api/schedule-exceptions/{exc_id}").status_code == 200)
    before = succeeded_count()
    time.sleep(1.8)
    check("删除停机日后定时恢复 SUCCEEDED", succeeded_count() > before,
          f"{before} -> {succeeded_count()}")

    # scope=selected 不影响未列入的任务
    r = client.post("/api/schedule-exceptions",
                    json={**payload, "reason": "only_selected", "scope": "selected",
                          "pipeline_ids": ["always_fail"]})
    sel_id = r.json()["id"]
    before = succeeded_count()
    time.sleep(2.5)
    after = succeeded_count()
    if after <= before:
        recent = client.get("/api/runs",
                            params={"pipeline_id": "cron_seconds", "page_size": 6}).json()["items"]
        probe = [(i["status"], (i.get("error") or "")[:60]) for i in recent]
        print(f"  [PROBE] 当前停机记录: "
              f"{[(i['id'], i['scope'], i['pipeline_ids']) for i in client.get('/api/schedule-exceptions').json()['items']]}")
        print(f"  [PROBE] cron_seconds 最近 run: {probe}")
    check("scope=selected 未列入任务正常执行", after > before,
          f"{before} -> {after}")
    client.delete(f"/api/schedule-exceptions/{sel_id}")


def test_ui_pipeline_schedules(client):
    print("== UI 任务 schedule 配置（cron 列表/interval/date） ==")
    from flowdeck.config import settings

    if "api_ds" not in settings.datasources:
        settings.datasources["api_ds"] = "mssql://verify/api-ds"

    base = {
        "name": "schedule 形态任务",
        "task_type": "sql",
        "sql_text": "SELECT 1",
        "datasource": "api_ds",
        "enabled": True,
    }

    # cron 列表 → 两个独立 trigger
    r = client.post("/api/ui-pipelines", json={
        **base, "id": "ui_sched_crons",
        "schedule": {"type": "cron", "cron": ["0 7 * * *", "0 8 * * *"]}})
    check("create cron 列表 200", r.status_code == 200, r.text[:200])
    jobs = [j.id for j in orchestrator.scheduler.get_jobs() if j.id.startswith("ui_sched_crons__")]
    check("cron 列表注册 2 个 job",
          f"ui_sched_crons__ui_sched_crons_trigger_1" in jobs
          and f"ui_sched_crons__ui_sched_crons_trigger_2" in jobs, str(jobs))

    # interval
    r = client.post("/api/ui-pipelines", json={
        **base, "id": "ui_sched_interval", "schedule": {"type": "interval", "minutes": 30}})
    check("create interval 200", r.status_code == 200, r.text[:200])
    jobs = [j.id for j in orchestrator.scheduler.get_jobs() if j.id.startswith("ui_sched_interval__")]
    check("interval 注册 1 个 job", len(jobs) == 1, str(jobs))

    # date 一次性
    r = client.post("/api/ui-pipelines", json={
        **base, "id": "ui_sched_date",
        "schedule": {"type": "date", "run_at": "2027-01-01 09:00:00"}})
    check("create date 200", r.status_code == 200, r.text[:200])
    jobs = [j.id for j in orchestrator.scheduler.get_jobs() if j.id.startswith("ui_sched_date__")]
    check("date 注册 1 个 job", len(jobs) == 1, str(jobs))

    # 回读 schedule 字段
    row = next(i for i in client.get("/api/ui-pipelines").json()["items"]
               if i["id"] == "ui_sched_interval")
    check("list 回读 schedule", row.get("schedule") == {"type": "interval", "minutes": 30}, str(row.get("schedule")))

    # 校验分支
    r = client.post("/api/ui-pipelines", json={**base, "id": "ui_sched_bad1",
                                               "schedule": {"type": "interval"}})
    check("interval 缺参数 422", r.status_code == 422, r.text[:160])
    r = client.post("/api/ui-pipelines", json={**base, "id": "ui_sched_bad2",
                                               "schedule": {"type": "date"}})
    check("date 缺 run_at 422", r.status_code == 422, r.text[:160])
    r = client.post("/api/ui-pipelines", json={**base, "id": "ui_sched_bad3",
                                               "schedule": {"type": "monthly"}})
    check("未知类型 422", r.status_code == 422, r.text[:160])
    r = client.post("/api/ui-pipelines", json={**base, "id": "ui_sched_bad4",
                                               "schedule": {"type": "cron", "cron": "0 7 * * *"},
                                               "cron": "0 9 * * *"})
    check("schedule 与 cron 同时提供 422", r.status_code == 422, r.text[:160])

    for pid in ("ui_sched_crons", "ui_sched_interval", "ui_sched_date"):
        client.delete(f"/api/ui-pipelines/{pid}")
    remaining = [i["id"] for i in client.get("/api/ui-pipelines").json()["items"]
                 if i["id"].startswith("ui_sched_")]
    check("清理后无残留", not remaining, str(remaining))


def test_rerun_endpoint(client):
    print("== 运行历史重跑 / 断点续跑 ==")
    check("rerun 未知 run 404", client.post("/api/runs/99999999/rerun", json={}).status_code == 404)

    # 整条重跑失败 run（always_fail 单任务必失败）
    r = client.post("/api/pipelines/always_fail/run", json={})
    src_id = r.json()["run_id"]
    wait_status(client, src_id, {"failed"})
    r = client.post(f"/api/runs/{src_id}/rerun", json={"resume": False})
    check("rerun 失败 run 200", r.status_code == 200, r.text[:160])
    data = r.json()
    check("rerun 返回 run_id 且 resume_from=None",
          isinstance(data.get("run_id"), int) and data.get("resume_from") is None, str(data))
    rerun_detail = client.get(f"/api/runs/{data['run_id']}").json()
    check("rerun run reason=rerun + source_run_id 追溯",
          rerun_detail.get("reason") == "rerun" and rerun_detail.get("source_run_id") == src_id,
          str({k: rerun_detail.get(k) for k in ("reason", "source_run_id")}))
    wait_status(client, data["run_id"], {"failed"})

    # 断点续跑：两任务链 t1 成功 t2 失败 → 从 boom2 续跑
    r = client.post("/api/pipelines/resume_chain/run", json={})
    chain_src = r.json()["run_id"]
    wait_status(client, chain_src, {"failed"})
    r = client.post(f"/api/runs/{chain_src}/rerun", json={"resume": True})
    check("resume 失败 run 200 且 resume_from=chain_step2",
          r.status_code == 200 and r.json().get("resume_from") == "chain_step2", r.text[:160])
    resume_id = r.json()["run_id"]
    wait_status(client, resume_id, {"succeeded", "failed"})
    detail = client.get(f"/api/runs/{resume_id}").json()
    statuses = [(t.get("task_id"), t.get("status")) for t in detail.get("task_runs", [])]
    check("resume run：t1 SKIPPED（复用输出）、t2 真实执行",
          statuses == [("chain_step1", "skipped"), ("chain_step2", "failed")], str(statuses))
    check("resume run reason=rerun + source_run_id=原 run",
          detail.get("reason") == "rerun" and detail.get("source_run_id") == chain_src,
          str({k: detail.get(k) for k in ("reason", "source_run_id")}))

    # 全成功 run 的 resume → 422（没有失败任务）
    r = client.post("/api/pipelines/manual_params/run", json={})
    ok_id = r.json()["run_id"]
    wait_status(client, ok_id, {"succeeded"})
    r = client.post(f"/api/runs/{ok_id}/rerun", json={"resume": True})
    check("全成功 run resume 422", r.status_code == 422, r.text[:160])

    # 整条重跑成功 run
    r = client.post(f"/api/runs/{ok_id}/rerun", json={"resume": False})
    check("rerun 成功 run 200", r.status_code == 200, r.text[:160])
    rerun_ok = wait_status(client, r.json()["run_id"], {"succeeded", "failed"})
    check("rerun 成功 run 最终 SUCCEEDED", rerun_ok.get("status") == "succeeded", str(rerun_ok.get("status")))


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
    global _SERVER_RECEIVED
    httpd, http_base, http_received = _start_verify_http_server()
    _SERVER_RECEIVED = http_received
    print(f"验证 HTTP 服务: {http_base}")
    try:
        from flowdeck.tasks.http_executor import clear_token_cache

        _install_verify_credentials(http_base)
        clear_token_cache()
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
            test_ui_credentials(client)
            test_ui_param_defs(client)
            test_ui_http_tasks(client, http_base)
            test_ui_python_tasks(client)
            test_ui_param_extract(client)
            test_ui_pipelines(client)
            test_schedule_exceptions(client)
            test_ui_pipeline_schedules(client)
            test_rerun_endpoint(client)
            test_spa_fallback(client)
            test_cleanup_full_wipe(client)
        test_subprocess()
    finally:
        httpd.shutdown()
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
