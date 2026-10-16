"""可选的 HTTP Basic Auth。"""

import secrets

from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPBasic, HTTPBasicCredentials

from flowdeck.config import settings


def get_auth_dependency():
    """根据配置返回鉴权依赖。

    - settings.auth 未配置：返回 no-op 依赖（开箱即用）
    - 已配置：返回 HTTP Basic 校验依赖（错误时 401 + WWW-Authenticate）
    """
    if settings.auth is None:

        def no_auth() -> None:
            return None

        return no_auth

    security = HTTPBasic()

    def basic_auth(
        credentials: HTTPBasicCredentials = Depends(security),
    ) -> str:
        username_ok = secrets.compare_digest(
            credentials.username.encode("utf-8"),
            settings.auth.username.encode("utf-8"),
        )
        password_ok = secrets.compare_digest(
            credentials.password.encode("utf-8"),
            settings.auth.password.encode("utf-8"),
        )

        if not (username_ok and password_ok):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="用户名或密码错误",
                headers={"WWW-Authenticate": "Basic"},
            )

        return credentials.username

    return basic_auth
