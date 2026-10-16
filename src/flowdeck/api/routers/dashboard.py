"""dashboard 路由：今日/近 7 天状态汇总 + 最近失败 + 未来 24h 计划运行。"""

from datetime import datetime, timedelta
from typing import Any, Dict, List

from fastapi import APIRouter

from flowdeck.database import repository
from flowdeck.orchestrator import orchestrator

router = APIRouter(prefix="/dashboard", tags=["Dashboard"])

UPCOMING_WINDOW = timedelta(hours=24)
SYSTEM_JOB_PREFIX = "__flowdeck_"


def _bucket(counts: Dict[str, int]) -> Dict[str, int]:
    return {
        "total": sum(counts.values()),
        "succeeded": counts.get("succeeded", 0),
        "failed": counts.get("failed", 0),
        "running": counts.get("running", 0),
        "skipped": counts.get("skipped", 0),
    }


def _upcoming() -> List[Dict[str, Any]]:
    """调度器所有业务 job 的下一次运行时间（排除系统 job 与 UI 暂停/禁用），只取未来 24h。"""
    cutoff = datetime.now().astimezone() + UPCOMING_WINDOW
    items: List[Dict[str, Any]] = []

    for job in orchestrator.scheduler.get_jobs():
        if job.id is None or job.id.startswith(SYSTEM_JOB_PREFIX):
            continue

        entry = orchestrator._all_triggers.get(job.id)
        if entry is None:
            continue

        pipeline, trigger = entry
        if trigger.paused:
            continue
        if repository.is_pipeline_paused(pipeline.id):
            continue
        if repository.is_trigger_disabled(pipeline.id, trigger.id):
            continue

        next_run_time = job.next_run_time
        if next_run_time is None or next_run_time > cutoff:
            continue

        items.append(
            {
                "pipeline_id": pipeline.id,
                "name": pipeline.name,
                "trigger_id": trigger.id,
                "next_run_time": next_run_time,
            }
        )

    items.sort(key=lambda item: item["next_run_time"])
    return items


@router.get("/summary")
def summary():
    raw = repository.dashboard_summary()
    return {
        "today": _bucket(raw["today"]),
        "week": _bucket(raw["week"]),
        "recent_failed": raw["recent_failures"],
        "upcoming": _upcoming(),
    }
