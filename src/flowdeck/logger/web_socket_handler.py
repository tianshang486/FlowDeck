"""WebSocket 日志广播（不依赖 fastapi，纯 asyncio / 线程安全）。

logging 侧通过模块级单例 ``broadcast_handler`` 输出日志行；
API 层（异步 websocket 端点内）调用 ``broadcaster.register(ws)`` /
``broadcaster.unregister(ws)`` 接入真实连接。

相当于 plombery 的队列广播模式：emit 通过 ``run_coroutine_threadsafe``
把发送任务调度到目标连接所在的事件循环，本身不阻塞 logging 调用方。
"""

import asyncio
import logging
import threading
from typing import Any, List, Optional, Tuple


class Broadcaster:
    """线程安全的 WebSocket 连接注册器 + 日志行广播器。

    ws 类型为 Any（运行时为 fastapi/starlette WebSocket，
    只要求实现 ``send_text(str)`` 协程）。
    """

    def __init__(self) -> None:
        self._clients: List[Tuple[Any, asyncio.AbstractEventLoop]] = []
        self._lock = threading.Lock()

    def register(self, ws: Any) -> None:
        """注册一个 WebSocket 连接（应在其事件循环内调用）。"""
        try:
            loop: Optional[asyncio.AbstractEventLoop] = asyncio.get_running_loop()
        except RuntimeError:
            loop = None

        with self._lock:
            if all(client is not ws for client, _ in self._clients):
                self._clients.append((ws, loop))

    def unregister(self, ws: Any) -> None:
        with self._lock:
            self._clients = [
                (client, loop)
                for client, loop in self._clients
                if client is not ws
            ]

    def broadcast(self, line: str) -> None:
        """把一行日志广播给所有已注册连接（线程安全、非阻塞）。"""
        with self._lock:
            clients = list(self._clients)

        for ws, loop in clients:
            self._send(ws, loop, line)

    def _send(
        self,
        ws: Any,
        loop: Optional[asyncio.AbstractEventLoop],
        line: str,
    ) -> None:
        if loop is None or not loop.is_running():
            return

        try:
            future = asyncio.run_coroutine_threadsafe(ws.send_text(line), loop)
            # 消费可能的异常，避免未处理的 Future 告警
            future.add_done_callback(lambda f: f.cancelled() or f.exception())
        except Exception:
            self.unregister(ws)


broadcaster = Broadcaster()


class WebSocketBroadcastHandler(logging.Handler):
    """把格式化后的日志行广播到所有已注册的 WebSocket。"""

    def emit(self, record: logging.LogRecord) -> None:
        try:
            broadcaster.broadcast(self.format(record))
        except Exception:
            self.handleError(record)


broadcast_handler = WebSocketBroadcastHandler()
