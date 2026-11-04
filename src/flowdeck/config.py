"""FlowDeck 配置。

优先级：init 参数 > 环境变量（前缀 ``FLOWDECK_``）> yaml 配置文件 > 默认值。

yaml 文件路径：环境变量 ``FLOWDECK_CONFIG`` 指定，否则尝试
``./flowdeck.config.yaml``；文件不存在时静默使用默认值，不报错。
"""

import os
from pathlib import Path
from typing import Annotated, Any, Dict, List, Literal, Optional, Tuple, Type, Union

import yaml
from pydantic import BaseModel, ConfigDict, Field, field_validator
from pydantic.fields import FieldInfo
from pydantic_settings import (
    BaseSettings,
    PydanticBaseSettingsSource,
    SettingsConfigDict,
)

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


class DatasourceSpec(BaseModel):
    """数据源模板（「选类型 → 填信息」模式，驱动由 FlowDeck 按 type 决定）。

    特殊数据库/特殊参数走逃生口：datasources 的值直接写字符串连接串
    （ODBC 连接串或 SQLAlchemy URL），加载时做格式校验。
    """

    type: Literal["mssql", "mysql", "postgres"]
    host: str = Field(min_length=1)
    database: str = Field(min_length=1)
    port: Optional[int] = None
    """None → 类型默认端口（mssql 1433 / mysql 3306 / postgres 5432）。"""
    username: Optional[str] = None
    password: Optional[str] = None
    driver: Optional[str] = None
    """mssql 专用：缺省 ODBC Driver 17 for SQL Server。"""

    model_config = ConfigDict(extra="forbid")
    """未知字段直接报错（防 passwd/db 之类拼错静默失效）。"""


# 自定义连接串（字符串逃生口）：SQLAlchemy URL 不做 scheme 白名单——
# 支持面由用户 pip 安装的方言包决定（业界标准做法，Airflow/Superset 同思路）；
# ODBC 连接串（k=v; 结构）单独校验格式


class BasicCredential(BaseModel):
    """HTTP Basic 认证（用户名 + 密码）。"""

    type: Literal["basic"]
    username: str = Field(min_length=1)
    password: str

    model_config = ConfigDict(extra="forbid")


class BearerCredential(BaseModel):
    """静态 Bearer Token（Authorization: Bearer <token>）。"""

    type: Literal["bearer"]
    token: str = Field(min_length=1)

    model_config = ConfigDict(extra="forbid")


class ApiKeyCredential(BaseModel):
    """API Key：放在请求头或查询参数里（键名可自定义）。"""

    type: Literal["api_key"]
    key: str = Field(min_length=1)
    """键名（如 X-API-Key / api_key）"""
    value: str = Field(min_length=1)
    in_: Literal["header", "query"] = Field(default="header", alias="in")
    """放置位置：header（默认）或 query"""

    model_config = ConfigDict(extra="forbid", populate_by_name=True)


class OAuth2ClientCredentials(BaseModel):
    """OAuth2 客户端凭证模式：执行时向 token_url 换 token（带缓存）。"""

    type: Literal["oauth2_client_credentials"]
    token_url: str = Field(min_length=1)
    client_id: str = Field(min_length=1)
    client_secret: str = Field(min_length=1)
    scope: Optional[str] = None

    model_config = ConfigDict(extra="forbid")


ApiCredentialSpec = Annotated[
    Union[
        BasicCredential,
        BearerCredential,
        ApiKeyCredential,
        OAuth2ClientCredentials,
    ],
    Field(discriminator="type"),
]
"""HTTP 任务凭证（按 type 判别联合）：变体各自 extra="forbid"，
未知字段/拼错的键名直接报错，不静默失效（同 DatasourceSpec 约定）。"""


def validate_custom_conn_str(name: str, value: str) -> str:
    """校验字符串形态的数据源值（自定义连接串逃生口），不合法抛 ValueError。

    - SQLAlchemy URL：结构可解析即可（scheme 合法性由 SQLAlchemy 方言机制
      在运行时判定，未装方言包会在 UI 标注并给安装提示）；
    - ODBC 连接串：至少含一组 ``键=值``。
    """
    value = value.strip()
    if not value:
        raise ValueError(f"数据源 `{name}` 的连接串不能为空")
    if "://" in value:
        from sqlalchemy.engine import make_url

        try:
            make_url(value)
        except Exception as exc:
            raise ValueError(
                f"数据源 `{name}` 的连接串无法解析（{exc}）"
            ) from exc
        return value
    if not any("=" in part for part in value.split(";")):
        raise ValueError(
            f"数据源 `{name}` 的连接串既不是 URL 也不是 ODBC 连接串"
            "（应为 scheme://... 或 键=值;键=值 形式）"
        )
    return value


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
    trust_proxy_headers: bool = False
    """是否信任 X-Forwarded-Proto / X-Forwarded-Host（默认关闭）。

    FlowDeck 会用最近一次面板访问的地址自动推断通知链接基地址；只有部署在
    反向代理之后、且由代理写入这些头时才应开启（FLOWDECK_TRUST_PROXY_HEADERS=true），
    否则不采信任何客户端可伪造的转发头。
    """
    auth: Optional[AuthSettings] = None
    datasources: Dict[str, Union[str, DatasourceSpec]] = {}
    """数据源表（名称 → 模板 DatasourceSpec 或自定义连接串字符串），
    UI SQL/存储过程任务按名称引用。

    - 模板式（推荐）：{"type": "mssql"|"mysql"|"postgres", "host": ...,
      "database": ...}，驱动由 type 决定，无需关心驱动安装；
    - 字符串 = 自定义连接串逃生口（ODBC 连接串或 SQLAlchemy URL，
      加载时校验格式）。

    凭证只在配置文件（datasources 段）维护，DB 中的任务只存名称，不入库。
    """
    api_credentials: Dict[str, ApiCredentialSpec] = {}
    """HTTP 任务凭证表（名称 → 凭证定义），UI 的 http 任务按名称引用。

    支持 basic / bearer / api_key / oauth2_client_credentials 四种类型，
    yaml 里按 ``type`` 判别（键名前加 ``in`` 表示放在 header 还是 query）。

    与 datasources 同一条铁律：真实密钥只在配置文件维护，DB 中的任务
    只存凭证名称，密钥绝不入库、不出现在任何接口响应里。
    """

    @field_validator("datasources")
    @classmethod
    def _validate_datasources(cls, value: Dict[str, Union[str, DatasourceSpec]]):
        for name, item in value.items():
            if isinstance(item, str):
                validate_custom_conn_str(name, item)
        return value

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
