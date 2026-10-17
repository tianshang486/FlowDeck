"""schedule_exceptions 路由：停机日历（节假日/临时停机）的增删改查。

停机日只拦截定时触发（executor 拦截点记 SKIPPED + 原因），手动运行不受影响；
生效范围可选：全部任务（scope=all）或指定任务（scope=selected + pipeline_ids）。
"""

import json
import logging
from datetime import date
from typing import List, Optional

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from flowdeck.database import repository

router = APIRouter(prefix="/schedule-exceptions", tags=["Schedule Exceptions"])

_logger = logging.getLogger(__name__)

MAX_REASON_LENGTH = 100


def _parse_date(value: str, field: str) -> date:
    try:
        return date.fromisoformat(str(value).strip())
    except ValueError as exc:
        raise HTTPException(
            status_code=422, detail=f"{field} 格式无效 `{value}`，应为 YYYY-MM-DD"
        ) from exc


def _validate(data: "ScheduleExceptionInput") -> None:
    if data.scope not in ("all", "selected"):
        raise HTTPException(status_code=422, detail="生效范围必须是 all 或 selected")
    if data.scope == "selected" and not data.pipeline_ids:
        raise HTTPException(
            status_code=422, detail="生效范围为指定任务时，至少选择一个任务"
        )
    if len(data.reason) > MAX_REASON_LENGTH:
        raise HTTPException(
            status_code=422, detail=f"停机原因过长（最多 {MAX_REASON_LENGTH} 字）"
        )


def _row_to_dict(row) -> dict:
    return {
        "id": row.id,
        "start_date": row.start_date.strftime("%Y-%m-%d"),
        "end_date": row.end_date.strftime("%Y-%m-%d"),
        "reason": row.reason,
        "scope": row.scope,
        "pipeline_ids": json.loads(row.pipeline_ids) if row.pipeline_ids else [],
        "created_at": row.created_at,
    }


class ScheduleExceptionInput(BaseModel):
    start_date: str
    """生效起始日期（YYYY-MM-DD，含）"""
    end_date: str
    """生效结束日期（YYYY-MM-DD，含）"""
    reason: str = Field(default="", max_length=MAX_REASON_LENGTH)
    """停机原因（记入被跳过 run 的信息中）"""
    scope: str = "all"
    """all = 全部任务；selected = 仅 pipeline_ids 内的任务"""
    pipeline_ids: Optional[List[str]] = None
    """scope=selected 时生效的任务 id 列表"""


@router.get("")
def list_exceptions():
    rows = repository.list_schedule_exceptions()
    return {"items": [_row_to_dict(row) for row in rows]}


@router.post("")
def create_exception(data: ScheduleExceptionInput):
    start = _parse_date(data.start_date, "start_date")
    end = _parse_date(data.end_date, "end_date")
    if end < start:
        raise HTTPException(status_code=422, detail="end_date 不能早于 start_date")
    _validate(data)

    row = repository.create_schedule_exception(
        {
            "start_date": start,
            "end_date": end,
            "reason": data.reason.strip(),
            "scope": data.scope,
            "pipeline_ids": (
                json.dumps(data.pipeline_ids, ensure_ascii=False)
                if data.scope == "selected" and data.pipeline_ids
                else None
            ),
        }
    )
    _logger.info(
        "Schedule exception created: %s ~ %s scope=%s (%s)",
        row.start_date,
        row.end_date,
        row.scope,
        row.reason,
    )
    return _row_to_dict(row)


@router.put("/{exception_id}")
def update_exception(exception_id: int, data: ScheduleExceptionInput):
    row = repository.get_schedule_exception(exception_id)
    if row is None:
        raise HTTPException(status_code=404, detail=f"停机日 {exception_id} 不存在")

    start = _parse_date(data.start_date, "start_date")
    end = _parse_date(data.end_date, "end_date")
    if end < start:
        raise HTTPException(status_code=422, detail="end_date 不能早于 start_date")
    _validate(data)

    row = repository.update_schedule_exception(
        exception_id,
        {
            "start_date": start,
            "end_date": end,
            "reason": data.reason.strip(),
            "scope": data.scope,
            "pipeline_ids": (
                json.dumps(data.pipeline_ids, ensure_ascii=False)
                if data.scope == "selected" and data.pipeline_ids
                else None
            ),
        },
    )
    return _row_to_dict(row)


@router.delete("/{exception_id}")
def delete_exception(exception_id: int):
    if not repository.delete_schedule_exception(exception_id):
        raise HTTPException(status_code=404, detail=f"停机日 {exception_id} 不存在")
    return {"deleted": exception_id}
