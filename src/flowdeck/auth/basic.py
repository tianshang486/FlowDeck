"""可选的 HTTP Basic Auth（DB 运行时配置优先，yaml 配置兜底）。

设置页保存认证配置后即时生效（每次请求时判定），无需重启。
优先级：DB app_settings.auth_config（未设置行时忽略）> yaml settings.auth > 不启用。
"""

import secrets
from typing import Optional, Tuple

from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPBasic, HTTPBasicCredentials

from flowdeck.config import settings


def _resolve_auth() -> Optional[Tuple[str, str]]:
    """解析当前生效的认证凭证 (username, password)；都不启用时返回 None。"""
    from flowdeck.database import repository  # 延迟导入避免启动期 DB 未就绪

    cfg = repository.get_auth_config()
    if cfg is not None:
        if cfg.get("enabled") and cfg.get("username") and cfg.get("password"):
            return str(cfg["username"]), str(cfg["password"])
        return None  # DB 已设置但禁用 = 显式关闭（覆盖 yaml）

    if settings.auth is not None:
        return settings.auth.username, settings.auth.password
    return None


def get_auth_dependency():
    """返回请求时判定认证的依赖（设置页改动即时生效，无需重启）。"""
    security = HTTPBasic(auto_error=False)

    def auth_guard(
        credentials: Optional[HTTPBasicCredentials] = Depends(security),
    ) -> Optional[str]:
        auth = _resolve_auth()
        if auth is None:
            return None

        if credentials is None:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="需要 Basic 认证",
                headers={"WWW-Authenticate": "Basic"},
            )

        username_ok = secrets.compare_digest(
            credentials.username.encode("utf-8"), auth[0].encode("utf-8")
        )
        password_ok = secrets.compare_digest(
            credentials.password.encode("utf-8"), auth[1].encode("utf-8")
        )

        if not (username_ok and password_ok):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="用户名或密码错误",
                headers={"WWW-Authenticate": "Basic"},
            )

        return credentials.username

    return auth_guard
