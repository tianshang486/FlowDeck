"""FlowDeck HTTP API：FastAPI 应用、路由挂载、WebSocket 日志流与 SPA 静态服务。

路由优先级（依赖 starlette 先注册先匹配）：
1. /api 业务路由（统一挂认证依赖；/api/health 与 WebSocket 免认证）；
2. SPA catch-all GET 路由（先于 mount 注册）：已存在的静态文件直接返回，
   其余非 /api 路径回退 index.html（前端 history 路由刷新不 404）；
3. / 静态 mount：兜住 catch-all 未覆盖的方法（StaticFiles 返回 405）。
"""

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
)

API_PREFIX = "/api"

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
        return FileResponse(_INDEX_FILE)

    # mount 在 catch-all 之后注册：GET/HEAD 由 catch-all 处理，其余方法落到这里
    app.mount("/", _spa_files, name="spa")
