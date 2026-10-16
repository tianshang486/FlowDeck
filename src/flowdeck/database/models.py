"""ORM 模型。

时间字段统一存 naive 本地时间（datetime.now()）：FlowDeck 定位为单机自托管
工具，统一使用本地时间可避免时区换算噪音，让 DB、日志与前端展示保持一致。
"""

from datetime import datetime
from typing import Optional

from sqlalchemy import (
    Boolean,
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
    """触发原因：manual / schedule / missed 等"""
    input_params: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    """运行输入参数（JSON 字符串）"""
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
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    source: Mapped[str] = mapped_column(String, default="ui")
    """规则来源：yaml（配置文件导入）/ ui（界面创建）"""
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now)
