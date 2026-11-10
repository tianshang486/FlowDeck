"""ORM 模型。

时间字段统一存 naive 本地时间（datetime.now()）：FlowDeck 定位为单机自托管
工具，统一使用本地时间可避免时区换算噪音，让 DB、日志与前端展示保持一致。
"""

from datetime import datetime
from typing import Optional

from sqlalchemy import (
    Boolean,
    Date,
    DateTime,
    Float,
    ForeignKey,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column

from .base import Base


class PipelineRun(Base):
    __tablename__ = "pipeline_runs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    pipeline_id: Mapped[str] = mapped_column(String, index=True)
    trigger_id: Mapped[str] = mapped_column(String, default="")
    status: Mapped[str] = mapped_column(String, default="pending")
    start_time: Mapped[datetime] = mapped_column(DateTime)
    end_time: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    duration: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    """运行时长（秒）"""
    reason: Mapped[Optional[str]] = mapped_column(String, default=None)
    """触发原因：manual / schedule / backfill / rerun / missed 等"""
    input_params: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    """运行输入参数（JSON 字符串）"""
    source_run_id: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    """重跑来源：rerun/断点续跑时指向被重跑的原始 run id"""
    error: Mapped[Optional[str]] = mapped_column(Text, nullable=True)


class TaskRun(Base):
    __tablename__ = "task_runs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    run_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("pipeline_runs.id"), index=True
    )
    task_id: Mapped[str] = mapped_column(String)
    status: Mapped[str] = mapped_column(String, default="pending")
    start_time: Mapped[Optional[datetime]] = mapped_column(DateTime)
    end_time: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    duration: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    """任务时长（秒）"""
    error: Mapped[Optional[str]] = mapped_column(Text, nullable=True)


class JobOverride(Base):
    """pipeline / trigger 的暂停与禁用状态。

    行存在 = 暂停/禁用；无行 = 活跃。
    pipeline 级暂停用空字符串 trigger_id 表示。
    """

    __tablename__ = "job_overrides"
    __table_args__ = (
        UniqueConstraint("pipeline_id", "trigger_id", name="uq_job_overrides"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    pipeline_id: Mapped[str] = mapped_column(String, index=True)
    trigger_id: Mapped[str] = mapped_column(String, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now)
    resume_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    """定时自动恢复时间（naive 本地时间）；None = 一直暂停。仅 pipeline 级暂停使用。"""


class AppSetting(Base):
    """运行时键值设置（如 retention_days）。

    优先级高于 yaml / 环境变量默认值，设置页修改后立即生效、重启保持。
    """

    __tablename__ = "app_settings"

    key: Mapped[str] = mapped_column(String, primary_key=True)
    value: Mapped[str] = mapped_column(Text)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, default=datetime.now, onupdate=datetime.now
    )


class NotificationRule(Base):
    __tablename__ = "notification_rules"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String)
    events: Mapped[str] = mapped_column(Text)
    """事件列表（JSON 数组字符串，如 ["failed","timeout"]）"""
    pipeline_pattern: Mapped[str] = mapped_column(String, default="")
    webhook_url: Mapped[str] = mapped_column(Text)
    template: Mapped[str] = mapped_column(String, default="json")
    mentioned_list: Mapped[str] = mapped_column(Text, default="")
    """@ 提醒的成员 userid 列表（JSON 数组字符串，如 ["ZhaiXiaoLong"]）"""
    channel: Mapped[Optional[str]] = mapped_column(String, nullable=True)
    """投递渠道：webhook（默认，NULL 视为 webhook）/ email（需设置页启用 SMTP）"""
    recipients: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    """email 渠道的收件人列表（JSON 数组字符串）"""
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    source: Mapped[str] = mapped_column(String, default="ui")
    """规则来源：yaml（配置文件导入）/ ui（界面创建）"""
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now)


class UIPipeline(Base):
    """界面定义的四类任务：sql / procedure / http / python（存 DB，改完即生效）。

    凭证不入库：sql/procedure 的 datasource 只存数据源名称、http 的 credential
    只存凭证名称，真实连接串/密钥在配置文件 ``flowdeck.config.yaml`` 的
    ``datasources`` / ``api_credentials`` 段由用户自己维护。
    """

    __tablename__ = "ui_pipelines"

    id: Mapped[str] = mapped_column(String, primary_key=True)
    name: Mapped[str] = mapped_column(String)
    description: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    task_type: Mapped[str] = mapped_column(String, default="sql")
    """任务类型：sql / procedure / http / python"""
    sql_text: Mapped[str] = mapped_column(Text)
    """任务主体文本：sql=脚本、procedure=存储过程名、python=脚本源码、http=不用（空串）"""
    params_json: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    """存储过程入参（JSON 对象字符串，值支持时间变量；其他类型不使用）"""
    datasource: Mapped[str] = mapped_column(String)
    """数据源名称（sql/procedure 使用；http/python 存空串占位）"""
    credential: Mapped[Optional[str]] = mapped_column(String, nullable=True)
    """API 凭证名称（http 任务；对应配置文件 api_credentials 段的键）"""
    request_json: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    """HTTP 请求规格（JSON 字符串：method/url/headers/query/body/auth 等）"""
    param_defs_json: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    """声明式动态参数定义（JSON 数组字符串：运行/补数时可传入的自定义变量）"""
    cron: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    """5 段式 cron 表达式，多个用换行分隔；空 = 无定时触发（纯手动）"""
    schedule_json: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    """通用调度配置（JSON 字符串，cron/interval/date），存在时优先于 cron 列"""
    timeout_seconds: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    """单次运行超时（秒），空 = 不限制"""
    retries: Mapped[int] = mapped_column(Integer, default=0)
    """失败额外重试次数（默认 0 不重试）"""
    retry_delay: Mapped[float] = mapped_column(Float, default=0.0)
    """重试间隔（秒）"""
    concurrency: Mapped[Optional[str]] = mapped_column(String, nullable=True)
    """并发策略：parallel=允许并行；skip=上次未结束则跳过本次（NULL 视为默认
    skip）；cancel_previous=取消在跑的旧 run 后执行"""
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    """禁用后不注册进调度器（界面改回启用即恢复）"""
    notify_enabled: Mapped[bool] = mapped_column(Boolean, default=False)
    """执行成功后把结果直发企业微信机器人（与通知规则的任务状态通知相互独立）"""
    notify_webhook: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    """企业微信群机器人 webhook 地址（只给本任务用）"""
    notify_format: Mapped[str] = mapped_column(String, default="auto")
    """消息格式：auto = 结构化结果用 markdown / 其余 text；也可强制 markdown / text"""
    notify_template: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    """通知正文模板（支持 ${占位符}；空 = 内置标准版式）"""
    notify_empty_policy: Mapped[str] = mapped_column(String, default="ignore")
    """结果为空时：ignore = 不发送；warn = 发送「执行结果为空」告警"""
    notify_image_enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    """表格类结果（SQL/存储过程）转成图片发送：企微 markdown 不支持表格，图片承载明细"""
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, default=datetime.now, onupdate=datetime.now
    )


class WebhookRobot(Base):
    """企业微信群机器人注册表：逻辑名 → webhook 地址。

    通知规则 / 任务结果直发等需要 webhook 的地方可直接按名选择，
    也可以手动粘贴地址（注册表只是「可选快捷方式」，不做强绑定）。
    """

    __tablename__ = "webhook_robots"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String, unique=True)
    """机器人逻辑名（如 计进预警 / 工序异常），唯一"""
    url: Mapped[str] = mapped_column(Text)
    """webhook 地址（企微完整 URL）"""
    note: Mapped[str] = mapped_column(String, default="")
    """备注（用途 / 所属 pipeline 等）"""
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now)


class ScheduleException(Base):
    """停机日历：指定日期（区间）内跳过定时触发，原因可查、范围可选。

    - 单日 = start_date == end_date；区间两头含闭；
    - scope = "all" 生效于全部任务；"selected" 时仅 pipeline_ids 列表内的任务；
    - 只拦截定时触发（reason="scheduled"），手动「立即运行」不受影响。
    """

    __tablename__ = "schedule_exceptions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    start_date: Mapped[datetime.date] = mapped_column(Date)
    """生效起始日期（含）"""
    end_date: Mapped[datetime.date] = mapped_column(Date)
    """生效结束日期（含）"""
    reason: Mapped[str] = mapped_column(String, default="")
    """停机原因（如 国庆节 / 设备检修），记入被跳过 run 的 error 字段"""
    scope: Mapped[str] = mapped_column(String, default="all")
    """生效范围：all = 全部任务；selected = 仅 pipeline_ids 内的任务"""
    pipeline_ids: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    """scope=selected 时生效的任务 id 列表（JSON 数组字符串）"""
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now)
