"""runs 路由：运行列表/详情/日志 JSONL/任务输出数据。"""

import json
from typing import Any, Dict, Optional

from fastapi import APIRouter, HTTPException, Query
from starlette.responses import PlainTextResponse

from flowdeck.database import repository
from flowdeck.schemas import PipelineRunStatus
from flowdeck.storage import get_logs_filename, read_task_data

router = APIRouter(prefix="/runs", tags=["Runs"])


def _serialize_run(run) -> Dict[str, Any]:
    return {
        "id": run.id,
        "pipeline_id": run.pipeline_id,
        "trigger_id": run.trigger_id,
        "status": run.status,
        "start_time": run.start_time,
        "end_time": run.end_time,
        "duration": run.duration,
        "reason": run.reason,
        "error": run.error,
    }


def _serialize_task_run(task_run) -> Dict[str, Any]:
    return {
        "id": task_run.id,
        "task_id": task_run.task_id,
        "status": task_run.status,
        "start_time": task_run.start_time,
        "end_time": task_run.end_time,
        "duration": task_run.duration,
        "error": task_run.error,
    }


@router.get("")
def list_runs(
    pipeline_id: Optional[str] = None,
    status: Optional[PipelineRunStatus] = None,
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=200),
):
    runs, total = repository.list_runs(
        pipeline_id=pipeline_id or None,
        status=status,
        page=page,
        page_size=page_size,
    )
    return {"items": [_serialize_run(run) for run in runs], "total": total}


@router.get("/{run_id}")
def get_run_detail(run_id: int):
    run = repository.get_run(run_id)
    if run is None:
        raise HTTPException(status_code=404, detail=f"运行记录 {run_id} 不存在")

    data = _serialize_run(run)
    data["input_params"] = json.loads(run.input_params) if run.input_params else None
    data["task_runs"] = [
        _serialize_task_run(task_run)
        for task_run in repository.get_task_runs(run_id)
    ]
    return data


@router.get("/{run_id}/logs")
def get_run_logs(run_id: int):
    logs_file = get_logs_filename(run_id)
    # errors=replace：历史遗留的非 utf-8 日志文件（如编码修复前 GBK 落盘的）
    # 返回时坏字节替换为 U+FFFD，不因单个坏字节 500
    content = (
        logs_file.read_text(encoding="utf-8", errors="replace")
        if logs_file.is_file()
        else ""
    )
    return PlainTextResponse(content, media_type="text/plain")


@router.get("/{run_id}/data/{task_id}")
def get_task_data(run_id: int, task_id: str):
    try:
        data = read_task_data(run_id, task_id)
    except ValueError:
        raise HTTPException(
            status_code=404, detail=f"运行 {run_id} 中不存在任务 {task_id}"
        )

    if data is None:
        raise HTTPException(
            status_code=404,
            detail=f"运行 {run_id} 中任务 {task_id} 无输出数据",
        )
    return data
