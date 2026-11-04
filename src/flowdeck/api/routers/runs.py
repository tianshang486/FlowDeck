"""runs 路由：运行列表/详情/日志 JSONL/任务输出数据/重跑与断点续跑。"""

import json
from datetime import datetime, timedelta
from typing import Any, Dict, Optional

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel
from starlette.responses import PlainTextResponse

from flowdeck.database import repository
from flowdeck.orchestrator import orchestrator
from flowdeck.schemas import PipelineRunStatus
from flowdeck.storage import get_logs_filename, read_task_data

router = APIRouter(prefix="/runs", tags=["Runs"])


def _error_summary(error: Any, limit: int = 200) -> Optional[str]:
    """错误摘要：traceback 取最后一行（异常类型与消息），否则截断。"""
    if not isinstance(error, str) or not error:
        return None
    lines = [line for line in error.strip().splitlines() if line.strip()]
    if len(lines) >= 2 and len(lines[-1]) <= limit:
        return lines[-1]
    return error if len(error) <= limit else error[:limit] + "…"


def _serialize_run(
    run, failure: Optional[Dict[str, Any]] = None
) -> Dict[str, Any]:
    data = {
        "id": run.id,
        "pipeline_id": run.pipeline_id,
        "trigger_id": run.trigger_id,
        "status": run.status,
        "start_time": run.start_time,
        "end_time": run.end_time,
        "duration": run.duration,
        "reason": run.reason,
        "source_run_id": run.source_run_id,
        "error": run.error,
    }
    if failure is not None:
        data["failed_task_id"] = failure.get("failed_task_id")
        data["failed_task_error"] = _error_summary(failure.get("failed_task_error"))
        data["rerun_count"] = failure.get("rerun_count", 0)
    return data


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
    since_hours: Optional[int] = Query(default=None, ge=1, le=24 * 365),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=200),
):
    """运行列表。since_hours 为相对当前时间的窗口（如 24 / 168），
    用于「最近报错」页按时间窗口过滤；失败 run 额外返回首个失败任务
    与已重跑次数（failed_task_id / failed_task_error / rerun_count）。"""
    since = (
        datetime.now() - timedelta(hours=since_hours) if since_hours else None
    )
    runs, total = repository.list_runs(
        pipeline_id=pipeline_id or None,
        status=status,
        page=page,
        page_size=page_size,
        since=since,
    )

    failures = repository.get_run_failure_details(
        [run.id for run in runs if run.status == PipelineRunStatus.FAILED.value]
    )
    return {
        "items": [
            _serialize_run(run, failures.get(run.id))
            for run in runs
        ],
        "total": total,
    }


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


class RerunInput(BaseModel):
    resume: bool = False
    """true = 断点续跑（从原 run 首个失败任务起，复用上游输出）；
    false = 整条重跑。"""



@router.post("/{run_id}/rerun")
def rerun_run(run_id: int, body: RerunInput):
    """重跑历史 run：复用原 run 的输入参数快照，reason=rerun 并记录来源。

    风险提示（前端确认弹窗同步展示）：任务可能写库，重跑会按原参数
    再次执行写操作；断点续跑只适合任务间有上下游数据流的 pipeline。
    """
    source_run = repository.get_run(run_id)
    if source_run is None:
        raise HTTPException(status_code=404, detail=f"运行记录 {run_id} 不存在")

    pipeline = orchestrator.get_pipeline(source_run.pipeline_id)
    if pipeline is None:
        raise HTTPException(
            status_code=422,
            detail=f"Pipeline {source_run.pipeline_id} 未注册（已被移除或服务重启后未加载），无法重跑",
        )

    # 输入参数快照复用（补数 run 也带 data_date 覆盖，一并还原）
    params = json.loads(source_run.input_params) if source_run.input_params else None

    resume_from: Optional[str] = None
    if body.resume:
        # 找原 run 首个非成功任务作为续跑起点（按 task_run 记录顺序）
        task_runs = repository.get_task_runs(run_id)
        first_failed = next(
            (tr for tr in task_runs if tr.status != PipelineRunStatus.SUCCEEDED.value),
            None,
        )
        if first_failed is None:
            raise HTTPException(
                status_code=422, detail="原运行没有失败任务，无需断点续跑"
            )
        if not any(task.id == first_failed.task_id for task in pipeline.tasks):
            raise HTTPException(
                status_code=422,
                detail=f"任务 {first_failed.task_id} 已不在当前 pipeline 定义中，无法断点续跑",
            )
        resume_from = first_failed.task_id

    try:
        new_run = orchestrator.run_pipeline_now(
            pipeline,
            params=params,
            reason="rerun",
            source_run_id=source_run.id,
            resume_from=resume_from,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    return {"run_id": new_run.id, "resume_from": resume_from}


@router.post("/{run_id}/kill")
async def kill_run(run_id: int):
    """停止正在执行的 run：向其协程投递 CancelledError。

    - run 落 FAILED 终态（error 注明用户 kill），后续可走重跑/断点续跑；
    - 取消在任务最近的 await 点生效，纯同步阻塞型任务会在执行完后才终止；
    - run 必须处于 RUNNING 且在本进程执行队列中，否则 422。
    """
    run = repository.get_run(run_id)
    if run is None:
        raise HTTPException(status_code=404, detail=f"运行记录 {run_id} 不存在")

    if run.status != PipelineRunStatus.RUNNING.value:
        raise HTTPException(
            status_code=422, detail="只有运行中（running）的运行才能停止"
        )

    if not orchestrator.cancel_run(run_id):
        raise HTTPException(
            status_code=422,
            detail="该运行不在当前进程的执行队列中，无法停止"
            "（可能为历史遗留状态，重启后会被崩溃恢复自动清理）",
        )

    return {"run_id": run_id, "killed": True}
