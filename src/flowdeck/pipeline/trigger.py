from typing import Any, Optional

from pydantic import BaseModel, model_validator

from ._utils import prettify_name


class Trigger(BaseModel):
    id: str
    name: Optional[str] = None
    # APScheduler 的 BaseTrigger 等，用 Any 避免在此处强依赖 apscheduler
    schedule: Any
    paused: bool = False

    @model_validator(mode="before")
    @classmethod
    def generate_default_name(cls, data: Any) -> Any:
        if isinstance(data, dict):
            if not data.get("name", None):
                data["name"] = prettify_name(data["id"]).title()

        return data
