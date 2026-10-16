from contextvars import ContextVar
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    # 仅为类型提示服务，避免 pipeline -> database 的运行时循环导入
    from flowdeck.database.models import PipelineRun
    from flowdeck.pipeline.pipeline import Pipeline
    from flowdeck.pipeline.task import Task

pipeline_context: ContextVar["Pipeline"] = ContextVar("pipeline")
task_context: ContextVar["Task"] = ContextVar("task")
# 运行时存 ORM PipelineRun 对象；手动运行等场景可能未设置（使用处需 get(None)）
run_context: ContextVar["PipelineRun"] = ContextVar("run")
