"""FlowDeck 配置。

优先级：init 参数 > 环境变量（前缀 ``FLOWDECK_``）> yaml 配置文件 > 默认值。

yaml 文件路径：环境变量 ``FLOWDECK_CONFIG`` 指定，否则尝试
``./flowdeck.config.yaml``；文件不存在时静默使用默认值，不报错。
"""

import os
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple, Type

import yaml
from pydantic import BaseModel
from pydantic.fields import FieldInfo
from pydantic_settings import (
    BaseSettings,
    PydanticBaseSettingsSource,
    SettingsConfigDict,
)

from flowdeck.notifications.rules import NotificationRuleSchema

DEFAULT_CONFIG_FILE = "flowdeck.config.yaml"


class AuthSettings(BaseModel):
    username: str
    password: str


class YamlConfigSettingsSource(PydanticBaseSettingsSource):
    """从 yaml 文件整体读取配置的自定义 settings source。"""

    def _read_file(self) -> Dict[str, Any]:
        path = Path(os.environ.get("FLOWDECK_CONFIG", DEFAULT_CONFIG_FILE))

        if not path.is_file():
            return {}

        with path.open("r", encoding="utf-8") as f:
            data = yaml.safe_load(f) or {}

        if not isinstance(data, dict):
            return {}

        return data

    def get_field_value(
        self, field: FieldInfo, field_name: str
    ) -> Tuple[Any, str, bool]:
        # __call__ 已整体覆盖为一次性读取文件，此方法不会被调用到
        return None, field_name, False

    def __call__(self) -> Dict[str, Any]:
        return self._read_file()


class Settings(BaseSettings):
    database_url: str = "sqlite:///./data/flowdeck.db"
    allowed_origins: List[str] = [
        "http://localhost:8655",
        "http://127.0.0.1:8655",
        "http://localhost:5173",
    ]
    storage_dir: str = ".flowdeck"
    retention_days: int = 90
    expected_utc_offset: str = "+08:00"
    """调度时区防漂移：服务器实际 UTC 偏移与该值不符时，启动日志与 /api/health 显式告警。"""
    auth: Optional[AuthSettings] = None
    notifications: List[NotificationRuleSchema] = []
    datasources: Dict[str, str] = {}
    """数据库连接串表（名称 → pyodbc 连接串），UI SQL/存储过程任务按名称引用。

    凭证只在配置文件（datasources 段）维护，DB 中的任务只存名称，不入库。
    """

    model_config = SettingsConfigDict(
        env_prefix="FLOWDECK_",
        extra="ignore",
    )

    @classmethod
    def settings_customise_sources(
        cls,
        settings_cls: Type[BaseSettings],
        init_settings: PydanticBaseSettingsSource,
        env_settings: PydanticBaseSettingsSource,
        dotenv_settings: PydanticBaseSettingsSource,
        file_secret_settings: PydanticBaseSettingsSource,
    ) -> Tuple[PydanticBaseSettingsSource, ...]:
        # 优先级：init > 环境变量 > yaml
        return (
            init_settings,
            env_settings,
            dotenv_settings,
            file_secret_settings,
            YamlConfigSettingsSource(settings_cls),
        )


settings = Settings()
