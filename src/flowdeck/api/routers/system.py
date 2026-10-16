"""system 路由：存储占用统计 / 立即清理 / 运行时设置（app_settings）。

设置页「数据管理」分区的后端支撑：
- retention_days 存 DB（app_settings），优先级高于 yaml/env 默认，改后立即生效；
- 「立即清理」复用定时清理逻辑（过期 runs + 孤儿文件兜底），返回清理量。
"""

from datetime import datetime, timedelta

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel
from typing import Optional

from flowdeck.config import settings
from flowdeck.database import repository
from flowdeck.orchestrator import run_retention_cleanup
from flowdeck.storage import get_storage_stats

router = APIRouter(prefix="/system", tags=["System"])


@router.get("/storage")
def storage():
    """存储占用：.flowdeck 下 logs/data 体积、DB run 数、按当前保留策略的待清理数。"""
    retention_days = repository.get_retention_days()
    retention_enabled = bool(retention_days and retention_days > 0)

    expired_runs = 0
    if retention_enabled:
        cutoff = datetime.now() - timedelta(days=retention_days)
        expired_runs = repository.count_runs_before(cutoff)

    return {
        "storage_dir": settings.storage_dir,
        "dirs": get_storage_stats(),
        "db_runs": repository.count_all_runs(),
        "expired_runs": expired_runs,
        "retention_days": retention_days,
        "retention_enabled": retention_enabled,
    }


class CleanupInput(BaseModel):
    days: Optional[int] = None
    """删除多少天前的数据（>=1）；0 = 清空全部（初始化）；None = 按当前保留策略。"""


@router.post("/cleanup")
def cleanup_now(body: Optional[CleanupInput] = None):
    """删除 N 天前数据（DB 运行记录与文件产物同步清理）。

    body.days>=1 时以该天数为准（设置页手输）；days=0 全量清空（初始化）；
    缺省按当前保留策略执行。
    """
    days = body.days if body is not None else None
    if days is not None and days < 0:
        raise HTTPException(status_code=422, detail="days 必须大于等于 0（0 表示清空全部）")
    try:
        result = run_retention_cleanup(days=days)
    except Exception:
        raise HTTPException(status_code=500, detail="清理失败，详见服务端日志")
    result["disabled"] = days is None and not (
        result.get("retention_days") and result["retention_days"] > 0
    )
    return result


class SystemSettingsUpdate(BaseModel):
    retention_days: Optional[int] = None
    """数据保留天数；0 或负数 = 关闭自动清理。None = 不修改该项。"""

    display_tz: Optional[str] = None
    """时区显示模式（server/utc/browser），纯展示层。None = 不修改该项。"""


_DISPLAY_TZ_OPTIONS = {"server", "utc", "browser"}


@router.get("/settings")
def get_system_settings():
    return {
        "retention_days": repository.get_retention_days(),
        "display_tz": repository.get_setting(repository.SETTING_DISPLAY_TZ) or "server",
    }


@router.put("/settings")
def update_system_settings(body: SystemSettingsUpdate):
    if body.retention_days is not None:
        if body.retention_days < 0:
            raise HTTPException(
                status_code=422, detail="retention_days 必须大于等于 0（0 表示关闭自动清理）"
            )
        repository.set_setting(
            repository.SETTING_RETENTION_DAYS, str(int(body.retention_days))
        )
    if body.display_tz is not None:
        if body.display_tz not in _DISPLAY_TZ_OPTIONS:
            raise HTTPException(
                status_code=422, detail="display_tz 只能是 server/utc/browser"
            )
        repository.set_setting(repository.SETTING_DISPLAY_TZ, body.display_tz)
    return get_system_settings()
