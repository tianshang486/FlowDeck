"""pipelines 路由：列表/详情/手动运行/暂停恢复（可定时自动恢复）/批量操作/触发器开关/未来触发时间/统计。"""

from datetime import datetime
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel

from flowdeck.database import repository
from flowdeck.orchestrator import orchestrator
from flowdeck.pipeline.pipeline import Pipeline
from flowdeck.pipeline.trigger import Trigger

router = APIRouter(prefix="/pipelines", tags=["Pipelines"])


def _get_pipeline_or_404(pipeline_id: str) -> Pipeline:
    pipeline = orchestrator.get_pipeline(pipeline_id)
    if pipeline is None:
        raise HTTPException(
            status_code=404, detail=f"Pipeline {pipeline_id} 不存在"
        )
    return pipeline


def _get_trigger_or_404(pipeline: Pipeline, trigger_id: str) -> Trigger:
    for trigger in pipeline.triggers:
        if trigger.id == trigger_id:
            return trigger
    raise HTTPException(status_code=404, detail=f"触发器 {trigger_id} 不存在")


def _parse_resume_at(value: Optional[str]) -> Optional[datetime]:
    """解析「暂停至」时间：支持 YYYY-MM-DD HH:MM（推荐）与 ISO 格式。

    naive 值按服务器本地时间理解；带时区的值转换为本地时间后去 tzinfo。
    必须是未来时间（过去的恢复时间会在下次触发时立即自动恢复，视为误操作）。
    """
    if value is None or not value.strip():
        return None

    value = value.strip()
    for fmt in ("%Y-%m-%d %H:%M", "%Y-%m-%d %H:%M:%S"):
        try:
            parsed = datetime.strptime(value, fmt)
            break
        except ValueError:
            continue
    else:
        try:
            parsed = datetime.fromisoformat(value)
        except ValueError as exc:
            raise HTTPException(
                status_code=422,
                detail=f"resume_at 格式无效 `{value}`："
                f"应为 YYYY-MM-DD HH:MM 或 ISO 时间",
            ) from exc
        if parsed.tzinfo is not None:
            parsed = parsed.astimezone().replace(tzinfo=None)

    if parsed <= datetime.now():
        raise HTTPException(
            status_code=422, detail="resume_at 必须晚于当前时间"
        )
    return parsed


def _last_run_summary(pipeline_id: str) -> Optional[Dict[str, Any]]:
    runs, _total = repository.list_runs(pipeline_id=pipeline_id, page=1, page_size=1)
    if not runs:
        return None
    run = runs[0]
    return {
        "id": run.id,
        "status": run.status,
        "start_time": run.start_time,
        "duration": run.duration,
        "reason": run.reason,
    }


def _serialize_trigger(
    pipeline: Pipeline, trigger: Trigger, pipeline_paused: bool
) -> Dict[str, Any]:
    disabled = repository.is_trigger_disabled(pipeline.id, trigger.id)
    # 代码级暂停 / UI 禁用 / pipeline 级暂停时不会真正执行，next_run_time 置 null
    next_run_time = None
    if not trigger.paused and not disabled and not pipeline_paused:
        job = orchestrator.get_job(pipeline.id, trigger.id)
        next_run_time = job.next_run_time if job else None

    return {
        "id": trigger.id,
        "name": trigger.name,
        "paused": trigger.paused,
        "disabled": disabled,
        "schedule_desc": str(trigger.schedule),
        "next_run_time": next_run_time,
    }


def _serialize_pipeline(pipeline: Pipeline) -> Dict[str, Any]:
    override = repository.get_pipeline_override(pipeline.id)
    pipeline_paused = override is not None
    triggers = [
        _serialize_trigger(pipeline, trigger, pipeline_paused)
        for trigger in pipeline.triggers
    ]
    active_times = [
        trigger["next_run_time"]
        for trigger in triggers
        if trigger["next_run_time"] is not None
    ]

    return {
        "id": pipeline.id,
        "name": pipeline.name,
        "description": pipeline.description,
        "task_count": len(pipeline.tasks),
        "has_params": pipeline.params is not None,
        "timeout_seconds": pipeline.timeout_seconds,
        "paused": pipeline_paused,
        "resume_at": override.resume_at if override else None,
        "triggers": triggers,
        "last_run": _last_run_summary(pipeline.id),
        "next_run_time": min(active_times) if active_times else None,
    }


@router.get("")
def list_pipelines():
    return {
        "pipelines": [
            _serialize_pipeline(pipeline)
            for pipeline in orchestrator.pipelines.values()
        ]
    }


@router.get("/{pipeline_id}")
def get_pipeline(pipeline_id: str):
    pipeline = _get_pipeline_or_404(pipeline_id)
    data = _serialize_pipeline(pipeline)
    data["tasks"] = [
        {"id": task.id, "name": task.name, "description": task.description}
        for task in pipeline.tasks
    ]
    data["params_schema"] = (
        pipeline.params.model_json_schema() if pipeline.params else None
    )
    return data


class RunInput(BaseModel):
    params: Optional[dict] = None


@router.post("/{pipeline_id}/run")
def run_pipeline(pipeline_id: str, body: RunInput):
    pipeline = _get_pipeline_or_404(pipeline_id)

    if pipeline.params is not None and body.params:
        try:
            pipeline.params(**body.params)
        except Exception as exc:
            raise HTTPException(
                status_code=422,
                detail=f"Pipeline {pipeline_id} 参数校验失败: {exc}",
            )

    try:
        run = orchestrator.run_pipeline_now(pipeline, params=body.params)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))

    return {"run_id": run.id}


@router.get("/{pipeline_id}/next-runs")
def get_next_runs(pipeline_id: str, count: int = Query(default=5, ge=1, le=100)):
    pipeline = _get_pipeline_or_404(pipeline_id)

    triggers = [
        {
            "trigger_id": trigger.id,
            "name": trigger.name,
            "paused": trigger.paused,
            "disabled": repository.is_trigger_disabled(pipeline.id, trigger.id),
            "next_runs": orchestrator.get_next_run_times(
                pipeline.id, trigger.id, count
            ),
        }
        for trigger in pipeline.triggers
    ]
    return {"triggers": triggers}


class PauseInput(BaseModel):
    resume_at: Optional[str] = None
    """暂停至指定时间（YYYY-MM-DD HH:MM / ISO）；空 = 一直暂停。"""


@router.post("/{pipeline_id}/pause")
def pause_pipeline(pipeline_id: str, body: Optional[PauseInput] = None):
    _get_pipeline_or_404(pipeline_id)
    resume_at = _parse_resume_at(body.resume_at if body else None)
    orchestrator.pause_pipeline(pipeline_id, resume_at=resume_at)
    override = repository.get_pipeline_override(pipeline_id)
    return {"paused": override is not None, "resume_at": override.resume_at if override else None}


@router.post("/{pipeline_id}/resume")
def resume_pipeline(pipeline_id: str):
    _get_pipeline_or_404(pipeline_id)
    orchestrator.resume_pipeline(pipeline_id)
    return {"paused": repository.is_pipeline_paused(pipeline_id), "resume_at": None}


class BatchPauseInput(BaseModel):
    ids: List[str]
    resume_at: Optional[str] = None


class BatchResumeInput(BaseModel):
    ids: List[str]


def _validate_batch_ids(ids: List[str]) -> None:
    missing = [pid for pid in ids if orchestrator.get_pipeline(pid) is None]
    if missing:
        raise HTTPException(
            status_code=404, detail=f"Pipeline 不存在: {', '.join(missing)}"
        )


@router.post("/batch-pause")
def batch_pause_pipelines(body: BatchPauseInput):
    """批量暂停：ids 里的全部 pipeline，可选统一恢复时间。"""
    _validate_batch_ids(body.ids)
    resume_at = _parse_resume_at(body.resume_at)
    for pipeline_id in body.ids:
        orchestrator.pause_pipeline(pipeline_id, resume_at=resume_at)
    return {"updated": len(body.ids), "resume_at": resume_at}


@router.post("/batch-resume")
def batch_resume_pipelines(body: BatchResumeInput):
    """批量恢复调度。"""
    _validate_batch_ids(body.ids)
    for pipeline_id in body.ids:
        orchestrator.resume_pipeline(pipeline_id)
    return {"updated": len(body.ids)}


@router.post("/{pipeline_id}/triggers/{trigger_id}/disable")
def disable_trigger(pipeline_id: str, trigger_id: str):
    pipeline = _get_pipeline_or_404(pipeline_id)
    _get_trigger_or_404(pipeline, trigger_id)
    orchestrator.disable_trigger(pipeline_id, trigger_id)
    return {"disabled": repository.is_trigger_disabled(pipeline_id, trigger_id)}


@router.post("/{pipeline_id}/triggers/{trigger_id}/enable")
def enable_trigger(pipeline_id: str, trigger_id: str):
    pipeline = _get_pipeline_or_404(pipeline_id)
    _get_trigger_or_404(pipeline, trigger_id)
    orchestrator.enable_trigger(pipeline_id, trigger_id)
    return {"disabled": repository.is_trigger_disabled(pipeline_id, trigger_id)}


@router.get("/{pipeline_id}/stats")
def get_pipeline_stats(pipeline_id: str, days: int = Query(default=90, ge=1, le=3650)):
    _get_pipeline_or_404(pipeline_id)
    return repository.pipeline_stats(pipeline_id, days=days)
