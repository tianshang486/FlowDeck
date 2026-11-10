"""FlowDeck HTTP API：FastAPI 应用、路由挂载、WebSocket 日志流与 SPA 静态服务。

路由优先级（依赖 starlette 先注册先匹配）：
1. /api 业务路由（统一挂认证依赖；/api/health 与 WebSocket 免认证）；
2. SPA catch-all GET 路由（先于 mount 注册）：已存在的静态文件直接返回，
   其余非 /api 路径回退 index.html（前端 history 路由刷新不 404）；
   带扩展名的静态资源（/assets/*.js 等）缺失时直接 404——回退 index.html
   会让浏览器收到 text/html 的 JS，报出难排查的 MIME 错误；
3. / 静态 mount：兜住 catch-all 未覆盖的方法（StaticFiles 返回 405）。

缓存策略：带内容 hash 的 /assets/* 长缓存 immutable；index.html（含 SPA
回退）no-cache，确保发新版后浏览器立刻拿到新的 chunk 清单，旧入口页不再
引用已不存在的 chunk。
"""

import logging
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import (
    Depends,
    FastAPI,
    HTTPException,
    Request,
    WebSocket,
    WebSocketDisconnect,
)
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.responses import FileResponse

from flowdeck._version import __version__
from flowdeck.auth.basic import get_auth_dependency
from flowdeck.config import settings
from flowdeck.database import repository
from flowdeck.logger.web_socket_handler import broadcaster
from flowdeck.orchestrator import orchestrator
from flowdeck.tasks.ui_registry import load_ui_pipelines

from .routers import (
    dashboard,
    health,
    notifications,
    pipelines,
    runs,
    schedule_exceptions,
    system,
    ui_pipelines,
    ui_task_tools,
    webhooks,
)

API_PREFIX = "/api"
_logger = logging.getLogger(__name__)

_FORWARDED_HEADERS = ("x-forwarded-proto", "x-forwarded-host")

_STATIC_DIR = Path(__file__).resolve().parent.parent / "static"  # 包根目录：src/flowdeck/static
_INDEX_FILE = _STATIC_DIR / "index.html"


@asynccontextmanager
async def _lifespan(_: FastAPI):
    repository.init_db()
    # UI 任务（DB 定义）加载进调度器：改完即生效，重启后自动恢复
    load_ui_pipelines()
    if not orchestrator.scheduler.running:
        orchestrator.start()
    try:
        yield
    finally:
        if orchestrator.scheduler.running:
            orchestrator.stop()


app = FastAPI(title="FlowDeck API", version=__version__, lifespan=_lifespan)

# CORS 允许来源：DB app_settings 优先（设置页可改，重启后生效），首次建库前回落 yaml/env 默认
app.add_middleware(
    CORSMiddleware,
    allow_origins=repository.get_allowed_origins(),
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


def _origin_from_request(request: Request) -> str:
    """从请求推断站点 origin（供通知链接自动学习）。

    - 默认（trust_proxy_headers=False）：不采信任何 X-Forwarded-*；
      携带转发头的请求直接跳过（避免客户端伪造头污染已学到的地址）；
    - 开启信任：优先 X-Forwarded-Proto / X-Forwarded-Host，缺省回落到
      请求 scheme 与 Host 头；
    - 返回 ``scheme://host``；非法/本机地址由 repository 侧统一过滤。
    """
    headers = request.headers
    has_forwarded = any(name in headers for name in _FORWARDED_HEADERS)

    if has_forwarded and not settings.trust_proxy_headers:
        return ""

    if has_forwarded:
        proto = (headers.get("x-forwarded-proto") or "").split(",")[0].strip()
        host = (headers.get("x-forwarded-host") or "").split(",")[0].strip()
        proto = proto or request.url.scheme
        host = host or headers.get("host", "")
    else:
        proto = request.url.scheme
        host = headers.get("host", "")

    return f"{proto}://{host}" if proto and host else ""


@app.middleware("http")
async def _learn_site_origin(request: Request, call_next):
    """记录最近一次面板/接口访问的 origin，用于通知链接自动推断。

    学习失败绝不影响请求本身；相同值不会重复写库（见 repository）。
    """
    try:
        origin = _origin_from_request(request)
        if origin:
            repository.record_learned_origin(origin)
    except Exception:
        _logger.debug("学习站点 origin 失败", exc_info=True)
    return await call_next(request)

# 认证依赖：业务路由统一挂载（include_router 时注入），/api/health 与 WS 免认证
auth_dep = get_auth_dependency()

app.include_router(health.router, prefix=API_PREFIX)
app.include_router(
    pipelines.router, prefix=API_PREFIX, dependencies=[Depends(auth_dep)]
)
app.include_router(runs.router, prefix=API_PREFIX, dependencies=[Depends(auth_dep)])
app.include_router(
    dashboard.router, prefix=API_PREFIX, dependencies=[Depends(auth_dep)]
)
app.include_router(
    notifications.router, prefix=API_PREFIX, dependencies=[Depends(auth_dep)]
)
app.include_router(
    webhooks.router, prefix=API_PREFIX, dependencies=[Depends(auth_dep)]
)
app.include_router(
    ui_pipelines.router, prefix=API_PREFIX, dependencies=[Depends(auth_dep)]
)
app.include_router(
    ui_task_tools.router, prefix=API_PREFIX, dependencies=[Depends(auth_dep)]
)
app.include_router(
    schedule_exceptions.router, prefix=API_PREFIX, dependencies=[Depends(auth_dep)]
)
app.include_router(
    system.router, prefix=API_PREFIX, dependencies=[Depends(auth_dep)]
)


# WebSocket 实时日志流（免认证；依赖 websockets 库，见 pyproject dependencies）
@app.websocket(API_PREFIX + "/ws/logs/{run_id}", name="ws-logs")
async def websocket_logs(websocket: WebSocket, run_id: int) -> None:
    """实时日志流：注册到 broadcaster 后保持连接，客户端消息仅作心跳。"""
    await websocket.accept()
    broadcaster.register(websocket)
    try:
        while True:
            await websocket.receive_text()
    except WebSocketDisconnect:
        pass
    finally:
        broadcaster.unregister(websocket)


if _INDEX_FILE.is_file():
    _spa_files = StaticFiles(html=True, directory=str(_STATIC_DIR))

    @app.middleware("http")
    async def _static_cache_headers(request: Request, call_next):
        """静态资源缓存头：/assets/*（文件名带 hash）长缓存；HTML 入口 no-cache。"""
        response = await call_next(request)
        path = request.url.path
        if path.startswith("/assets/") and response.status_code < 400:
            # 仅成功响应长缓存：缺失资源的 404 不能被浏览器缓存一年
            response.headers.setdefault(
                "Cache-Control", "public, max-age=31536000, immutable"
            )
        elif not path.startswith(API_PREFIX) and "text/html" in response.headers.get(
            "content-type", ""
        ):
            # index.html 及 SPA 路由回退：每次使用前必须向服务器校验
            response.headers.setdefault("Cache-Control", "no-cache")
        return response

    @app.get("/{full_path:path}", include_in_schema=False, name="spa-fallback")
    async def spa_fallback(full_path: str, request: Request):
        # /api 路径不走 SPA 回退（与 plombery 一致按字符串前缀判断）
        if full_path.startswith("api"):
            raise HTTPException(status_code=404, detail="Not Found")

        try:
            # 静态文件存在则交给 StaticFiles（etag / 304 / 目录 index 逻辑）
            return await _spa_files.get_response(full_path, request.scope)
        except StarletteHTTPException as exc:
            if exc.status_code != 404:
                raise
        # 缺失时：带扩展名的路径（/assets/xxx.js、favicon.ico 等）是确定的
        # 静态资源，直接 404，绝不回退 index.html（text/html 冒充 JS 的
        # MIME 报错难排查）；无扩展名的路径回退 index.html（SPA history 路由）
        if "." in full_path.rsplit("/", 1)[-1]:
            raise HTTPException(status_code=404, detail="Not Found")
        return FileResponse(_INDEX_FILE, headers={"Cache-Control": "no-cache"})

    # mount 在 catch-all 之后注册：GET/HEAD 由 catch-all 处理，其余方法落到这里
    app.mount("/", _spa_files, name="spa")
