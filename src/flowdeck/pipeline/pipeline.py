from typing import Any, List, Literal, Optional, Type

from pydantic import BaseModel, ConfigDict, Field, model_validator

from ._utils import prettify_name
from .task import Task
from .trigger import Trigger

# 并发策略：同一 pipeline 已有运行中 run 时的处理方式
ConcurrencyPolicy = Literal["parallel", "skip", "cancel_previous"]


class Pipeline(BaseModel):
    id: str
    tasks: List[Task]
    name: Optional[str]
    description: Optional[str] = None
    params: Optional[Type[BaseModel]] = Field(exclude=True, default=None)
    triggers: List[Trigger] = Field(default_factory=list)
    # FlowDeck 新增：单次运行超时（秒），None 表示不限制
    timeout_seconds: Optional[float] = None
    # FlowDeck 新增：并发策略（默认 skip 防止重叠触发的重复执行）：
    # - parallel：允许并行，互不等待（原行为）；
    # - skip：上次仍在跑 → 本次触发放弃，run 记 SKIPPED 留痕；
    # - cancel_previous：取消（kill）在跑的旧 run 后再执行本次。
    concurrency: ConcurrencyPolicy = "skip"

    model_config = ConfigDict(validate_assignment=True)

    @model_validator(mode="before")
    @classmethod
    def generate_default_name(cls, data: Any) -> Any:
        if isinstance(data, dict):
            if not data.get("name", None):
                data["name"] = prettify_name(data["id"]).title()

            if not data.get("description", None):
                data["description"] = cls.__doc__

        return data
