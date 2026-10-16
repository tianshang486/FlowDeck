"""FlowDeck：APScheduler 的现代化前台（兼容 plombery 的 Python API）。"""

from typing import List, Optional, Type

from pydantic import BaseModel

from .logger import get_logger
from .notifications import NotificationRule, notification_manager
from .orchestrator import orchestrator
from .pipeline import Pipeline, Task, Trigger, task
from .schemas import PipelineRunStatus
from ._version import __version__


def register_pipeline(
    id: str,
    tasks: List[Task],
    name: Optional[str] = None,
    description: Optional[str] = None,
    params: Optional[Type[BaseModel]] = None,
    triggers: Optional[List[Trigger]] = None,
    timeout_seconds: Optional[float] = None,
) -> Pipeline:
    """与 plombery 签名一致（扩展了可选的 timeout_seconds）：构造 Pipeline 并注册到调度器（幂等）。"""
    pipeline = Pipeline(
        id=id,
        tasks=tasks,
        name=name,
        description=description,
        params=params,
        triggers=triggers or [],
        timeout_seconds=timeout_seconds,
    )

    orchestrator.register_pipeline(pipeline)
    return pipeline


def get_app():
    """懒加载 FastAPI 应用（api 层由后续任务实现）。"""
    from .api import app

    return app


__all__ = [
    "__version__",
    "get_logger",
    "NotificationRule",
    "notification_manager",
    "orchestrator",
    "Pipeline",
    "Task",
    "Trigger",
    "task",
    "PipelineRunStatus",
    "register_pipeline",
    "get_app",
]
