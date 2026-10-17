"""system 路由：存储占用统计 / 立即清理 / 运行时设置（app_settings）。

设置页「数据管理」「服务配置」分区的后端支撑：
- retention_days / display_tz / expected_utc_offset / allowed_origins / auth
  存 DB（app_settings），优先级高于 yaml/env 默认，改后即时生效
  （allowed_origins 例外：CORSMiddleware 启动时绑定，需重启生效）；
- 「立即清理」复用定时清理逻辑（过期 runs + 孤儿文件兜底），返回清理量；
- database_url / storage_dir 属启动级配置只读展示，不入 DB。
"""

import json
import re
from datetime import datetime, timedelta

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel
from typing import List, Optional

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


class AuthConfigInput(BaseModel):
    enabled: bool
    username: Optional[str] = None
    """启用时必填（去首尾空白后非空）。"""
    password: Optional[str] = None
    """不传或空串 = 沿用已存密码（首次启用必须提供）。后端永不回显。"""


class SystemSettingsUpdate(BaseModel):
    retention_days: Optional[int] = None
    """数据保留天数；0 或负数 = 关闭自动清理。None = 不修改该项。"""

    display_tz: Optional[str] = None
    """时区显示模式（server/utc/browser），纯展示层。None = 不修改该项。"""

    expected_utc_offset: Optional[str] = None
    """时区校验期望偏移（+HH:MM / -HH:MM）；空串 = 关闭检测。None = 不修改该项。"""

    allowed_origins: Optional[List[str]] = None
    """CORS 允许来源列表（scheme://host[:port] 或 *）；重启后生效。None = 不修改该项。"""

    auth: Optional[AuthConfigInput] = None
    """Basic 认证配置；即时生效。None = 不修改该项。"""


_DISPLAY_TZ_OPTIONS = {"server", "utc", "browser"}
_OFFSET_RE = re.compile(r"^[+-]\d{2}:\d{2}$")
_ORIGIN_RE = re.compile(r"^(https?://[A-Za-z0-9.\-*]+(:\d+)?|\*)$")


def _validate_origins(raw: List[str]) -> List[str]:
    """CORS 来源校验：去空白、跳过空行、去重；非法格式或全空时 422。"""
    origins: List[str] = []
    for item in raw:
        origin = item.strip()
        if not origin:
            continue
        if not _ORIGIN_RE.fullmatch(origin):
            raise HTTPException(
                status_code=422,
                detail=f"来源格式不正确：{origin}（应为 scheme://host[:port] 或 *）",
            )
        if origin not in origins:
            origins.append(origin)
    if not origins:
        raise HTTPException(status_code=422, detail="允许来源至少填写一行有效地址")
    return origins


def _save_auth_config(auth: AuthConfigInput) -> None:
    """校验并写入 Basic 认证配置；关闭时保留已存凭证便于再次启用。"""
    username = (auth.username or "").strip()
    existing = repository.get_auth_config() or {}
    password = (auth.password or "").strip() or None

    if auth.enabled:
        if not username:
            raise HTTPException(status_code=422, detail="启用 Basic 认证必须填写用户名")
        if password is None:
            if not existing.get("password"):
                raise HTTPException(
                    status_code=422, detail="启用 Basic 认证必须设置密码"
                )
            password = str(existing["password"])
    else:
        password = password or existing.get("password")

    repository.set_setting(
        repository.SETTING_AUTH_CONFIG,
        json.dumps(
            {
                "enabled": bool(auth.enabled),
                "username": username,
                "password": password or "",
            },
            ensure_ascii=False,
        ),
    )


def _mask_db_url(url: str) -> str:
    """连接串脱敏展示：隐藏 user:password 中的密码段。"""
    return re.sub(r"(//[A-Za-z0-9._\-]+:)[^@/]+(@)", r"\1***\2", url)


def _auth_summary() -> dict:
    """当前生效的认证状态（密码永不回显）。"""
    cfg = repository.get_auth_config()
    if cfg is not None:
        return {
            "enabled": bool(cfg.get("enabled")),
            "username": cfg.get("username") or None,
            "has_password": bool(cfg.get("password")),
            "source": "db",
        }
    if settings.auth is not None:
        return {
            "enabled": True,
            "username": settings.auth.username,
            "has_password": True,
            "source": "yaml",
        }
    return {"enabled": False, "username": None, "has_password": False, "source": "none"}


@router.get("/settings")
def get_system_settings():
    return {
        "retention_days": repository.get_retention_days(),
        "display_tz": repository.get_setting(repository.SETTING_DISPLAY_TZ) or "server",
        "expected_utc_offset": repository.get_expected_utc_offset(),
        "allowed_origins": repository.get_allowed_origins(),
        "auth": _auth_summary(),
        "startup_config": {
            "database_url": _mask_db_url(settings.database_url),
            "storage_dir": settings.storage_dir,
        },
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
    if body.expected_utc_offset is not None:
        value = body.expected_utc_offset.strip()
        if value and not _OFFSET_RE.fullmatch(value):
            raise HTTPException(
                status_code=422,
                detail="expected_utc_offset 格式应为 +HH:MM 或 -HH:MM（留空表示关闭检测）",
            )
        repository.set_setting(repository.SETTING_EXPECTED_UTC_OFFSET, value)
    if body.allowed_origins is not None:
        origins = _validate_origins(body.allowed_origins)
        repository.set_setting(
            repository.SETTING_ALLOWED_ORIGINS, json.dumps(origins, ensure_ascii=False)
        )
    if body.auth is not None:
        _save_auth_config(body.auth)
    return get_system_settings()
