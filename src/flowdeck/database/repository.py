"""数据访问层（纯函数式仓储：每个函数内部自行开关 Session）。

时间统一使用 naive 本地时间（datetime.now()），见 models.py 的说明。
"""

import json
import threading
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional, Tuple, Union
from urllib.parse import urlsplit

from sqlalchemy import case, func, inspect, text

from flowdeck.config import settings
from flowdeck.notifications.rules import NotificationRuleSchema
from flowdeck.schemas import PipelineRunStatus

from . import models
from .base import Base, SessionLocal, get_engine


def _status_value(status: Union[str, PipelineRunStatus]) -> str:
    """接受 str 或 PipelineRunStatus，统一转成 str 存库。"""
    if isinstance(status, PipelineRunStatus):
        return status.value
    return status


def _local_midnight(now: Optional[datetime] = None) -> datetime:
    """本地时间当日零点。"""
    now = now or datetime.now()
    return now.replace(hour=0, minute=0, second=0, microsecond=0)


def _run_summary(run: models.PipelineRun) -> Dict[str, Any]:
    return {
        "id": run.id,
        "pipeline_id": run.pipeline_id,
        "trigger_id": run.trigger_id,
        "status": run.status,
        "start_time": run.start_time,
        "end_time": run.end_time,
        "duration": run.duration,
        "reason": run.reason,
        "error": run.error,
    }


# ---------------------------------------------------------------------------
# 初始化
# ---------------------------------------------------------------------------


def init_db() -> None:
    """创建全部表（幂等）+ 补齐新增列（SQLite create_all 不改已有表结构）。"""
    engine = get_engine()
    Base.metadata.create_all(bind=engine)
    _migrate_schema(engine)


def _migrate_schema(engine) -> None:
    """轻量迁移：按表逐列检查，缺列则 ALTER TABLE ADD COLUMN。"""
    inspector = inspect(engine)
    tables = set(inspector.get_table_names())

    if "job_overrides" in tables:
        columns = {col["name"] for col in inspector.get_columns("job_overrides")}
        if "resume_at" not in columns:
            with engine.begin() as conn:
                conn.execute(text("ALTER TABLE job_overrides ADD COLUMN resume_at DATETIME"))

    if "notification_rules" in tables:
        columns = {col["name"] for col in inspector.get_columns("notification_rules")}
        if "mentioned_list" not in columns:
            with engine.begin() as conn:
                conn.execute(
                    text("ALTER TABLE notification_rules ADD COLUMN mentioned_list TEXT")
                )
        for name, ddl in (("channel", "VARCHAR"), ("recipients", "TEXT")):
            if name not in columns:
                with engine.begin() as conn:
                    conn.execute(
                        text(f"ALTER TABLE notification_rules ADD COLUMN {name} {ddl}")
                    )

    if "pipeline_runs" in tables:
        columns = {col["name"] for col in inspector.get_columns("pipeline_runs")}
        if "source_run_id" not in columns:
            with engine.begin() as conn:
                conn.execute(
                    text("ALTER TABLE pipeline_runs ADD COLUMN source_run_id INTEGER")
                )

    if "ui_pipelines" in tables:
        columns = {col["name"] for col in inspector.get_columns("ui_pipelines")}
        pending = [
            ("schedule_json", "TEXT"),
            ("credential", "VARCHAR"),
            ("request_json", "TEXT"),
            ("param_defs_json", "TEXT"),
            ("concurrency", "VARCHAR"),
            ("notify_enabled", "BOOLEAN"),
            ("notify_webhook", "TEXT"),
            ("notify_format", "VARCHAR"),
            ("notify_template", "TEXT"),
            ("notify_empty_policy", "VARCHAR"),
            ("notify_image_enabled", "BOOLEAN"),
        ]
        missing = [(name, ddl) for name, ddl in pending if name not in columns]
        if missing:
            with engine.begin() as conn:
                for name, ddl in missing:
                    conn.execute(
                        text(f"ALTER TABLE ui_pipelines ADD COLUMN {name} {ddl}")
                    )


# ---------------------------------------------------------------------------
# Runs
# ---------------------------------------------------------------------------


def create_pipeline_run(
    pipeline_id: str,
    trigger_id: str,
    status: Union[str, PipelineRunStatus],
    start_time: datetime,
    reason: str = "manual",
    input_params: Optional[dict] = None,
    source_run_id: Optional[int] = None,
) -> models.PipelineRun:
    with SessionLocal() as db:
        run = models.PipelineRun(
            pipeline_id=pipeline_id,
            trigger_id=trigger_id,
            status=_status_value(status),
            start_time=start_time,
            reason=reason,
            input_params=(
                json.dumps(input_params, default=str, ensure_ascii=False)
                if input_params
                else None
            ),
            source_run_id=source_run_id,
        )
        db.add(run)
        db.commit()
        db.refresh(run)
        return run


def update_run_status(
    run_id: int,
    status: Union[str, PipelineRunStatus],
    end_time: Optional[datetime] = None,
    duration: Optional[float] = None,
    error: Optional[str] = None,
) -> Optional[models.PipelineRun]:
    with SessionLocal() as db:
        run = db.get(models.PipelineRun, run_id)
        if run is None:
            return None

        run.status = _status_value(status)
        if end_time is not None:
            run.end_time = end_time
        if duration is not None:
            run.duration = duration
        if error is not None:
            run.error = error

        db.commit()
        db.refresh(run)
        return run


def get_run(run_id: int) -> Optional[models.PipelineRun]:
    with SessionLocal() as db:
        return db.get(models.PipelineRun, run_id)


def list_runs(
    pipeline_id: Optional[str] = None,
    status: Optional[Union[str, PipelineRunStatus]] = None,
    page: int = 1,
    page_size: int = 20,
    order_desc: bool = True,
    since: Optional[datetime] = None,
) -> Tuple[List[models.PipelineRun], int]:
    with SessionLocal() as db:
        query = db.query(models.PipelineRun)

        if pipeline_id:
            query = query.filter(models.PipelineRun.pipeline_id == pipeline_id)
        if status:
            query = query.filter(models.PipelineRun.status == _status_value(status))
        if since:
            query = query.filter(models.PipelineRun.start_time >= since)

        total = query.count()

        order = (
            models.PipelineRun.id.desc()
            if order_desc
            else models.PipelineRun.id.asc()
        )
        runs = (
            query.order_by(order)
            .offset((page - 1) * page_size)
            .limit(page_size)
            .all()
        )

        return runs, total


def list_failed_recent(limit: int = 10) -> List[models.PipelineRun]:
    with SessionLocal() as db:
        return (
            db.query(models.PipelineRun)
            .filter(models.PipelineRun.status == PipelineRunStatus.FAILED.value)
            .order_by(models.PipelineRun.id.desc())
            .limit(limit)
            .all()
        )


def get_run_failure_details(run_ids: List[int]) -> Dict[int, Dict[str, Any]]:
    """批量补充失败 run 信息（最近报错页用）：

    - ``failed_task_id`` / ``failed_task_error``：该 run 第一个失败任务；
    - ``rerun_count``：以该 run 为来源的后续重跑次数（source_run_id 指向它）。
    """
    if not run_ids:
        return {}

    with SessionLocal() as db:
        failed_rows = (
            db.query(models.TaskRun)
            .filter(
                models.TaskRun.run_id.in_(run_ids),
                models.TaskRun.status == PipelineRunStatus.FAILED.value,
            )
            .order_by(models.TaskRun.id.asc())
            .all()
        )

        rerun_rows = (
            db.query(
                models.PipelineRun.source_run_id,
                func.count(models.PipelineRun.id),
            )
            .filter(models.PipelineRun.source_run_id.in_(run_ids))
            .group_by(models.PipelineRun.source_run_id)
            .all()
        )

    details: Dict[int, Dict[str, Any]] = {
        run_id: {"failed_task_id": None, "failed_task_error": None, "rerun_count": 0}
        for run_id in run_ids
    }
    for row in failed_rows:
        # 只取首个失败任务（顺序执行，后续任务不会再跑）
        if details[row.run_id]["failed_task_id"] is None:
            details[row.run_id]["failed_task_id"] = row.task_id
            details[row.run_id]["failed_task_error"] = row.error
    for source_run_id, count in rerun_rows:
        if source_run_id in details:
            details[source_run_id]["rerun_count"] = count
    return details


def get_first_failed_task(run_id: int) -> Optional[models.TaskRun]:
    """该 run 第一个失败任务（通知里定位失败任务用）；无则返回 None。"""
    with SessionLocal() as db:
        return (
            db.query(models.TaskRun)
            .filter(
                models.TaskRun.run_id == run_id,
                models.TaskRun.status == PipelineRunStatus.FAILED.value,
            )
            .order_by(models.TaskRun.id.asc())
            .first()
        )


def list_runs_by_statuses(
    statuses: List[Union[str, PipelineRunStatus]],
) -> List[models.PipelineRun]:
    """按状态集合查 runs（崩溃恢复用：启动时找遗留的 RUNNING/PENDING）。"""
    values = [_status_value(status) for status in statuses]
    with SessionLocal() as db:
        return (
            db.query(models.PipelineRun)
            .filter(models.PipelineRun.status.in_(values))
            .order_by(models.PipelineRun.id.asc())
            .all()
        )


def fail_running_task_runs(run_id: int, error: str) -> int:
    """把 run 下仍处于 RUNNING 的 task_runs 标记为 FAILED，返回条数（崩溃恢复用）。"""
    with SessionLocal() as db:
        rows = (
            db.query(models.TaskRun)
            .filter(
                models.TaskRun.run_id == run_id,
                models.TaskRun.status == PipelineRunStatus.RUNNING.value,
            )
            .all()
        )
        now = datetime.now()
        for row in rows:
            row.status = PipelineRunStatus.FAILED.value
            row.end_time = now
            row.duration = (now - row.start_time).total_seconds()
            row.error = error
        if rows:
            db.commit()
        return len(rows)


def delete_runs_before(cutoff: datetime) -> List[int]:
    """删除 start_time 早于 cutoff 的 runs（连同 task_runs），返回被删的 run id 列表。"""
    with SessionLocal() as db:
        ids = [
            row[0]
            for row in db.query(models.PipelineRun.id)
            .filter(models.PipelineRun.start_time < cutoff)
            .all()
        ]

        if ids:
            db.query(models.TaskRun).filter(
                models.TaskRun.run_id.in_(ids)
            ).delete(synchronize_session=False)
            db.query(models.PipelineRun).filter(
                models.PipelineRun.id.in_(ids)
            ).delete(synchronize_session=False)
            db.commit()

        return ids


def list_running_run_ids(
    pipeline_id: str, exclude_run_id: Optional[int] = None
) -> List[int]:
    """同 pipeline 仍处于 RUNNING 的 run id 列表（并发互斥判断用）。"""
    with SessionLocal() as db:
        query = db.query(models.PipelineRun.id).filter(
            models.PipelineRun.pipeline_id == pipeline_id,
            models.PipelineRun.status == PipelineRunStatus.RUNNING.value,
        )
        if exclude_run_id is not None:
            query = query.filter(models.PipelineRun.id != exclude_run_id)
        return [row[0] for row in query.all()]


def first_run_time(pipeline_id: str, trigger_id: str) -> Optional[datetime]:
    """该 trigger 最早一次 run 的开始时间（naive）；从未运行过返回 None。"""
    with SessionLocal() as db:
        return (
            db.query(func.min(models.PipelineRun.start_time))
            .filter(
                models.PipelineRun.pipeline_id == pipeline_id,
                models.PipelineRun.trigger_id == trigger_id,
            )
            .scalar()
        )


def count_runs_in_window(
    pipeline_id: str,
    trigger_id: str,
    start: datetime,
    end: datetime,
) -> int:
    """统计时间窗 [start, end) 内的运行数（missed 巡检用）。"""
    with SessionLocal() as db:
        return (
            db.query(func.count(models.PipelineRun.id))
            .filter(
                models.PipelineRun.pipeline_id == pipeline_id,
                models.PipelineRun.trigger_id == trigger_id,
                models.PipelineRun.start_time >= start,
                models.PipelineRun.start_time < end,
            )
            .scalar()
            or 0
        )


def count_all_runs() -> int:
    with SessionLocal() as db:
        return db.query(func.count(models.PipelineRun.id)).scalar() or 0


def count_runs_before(cutoff: datetime) -> int:
    """start_time 早于 cutoff 的 run 数量（按当前保留策略的「待清理数」）。"""
    with SessionLocal() as db:
        return (
            db.query(func.count(models.PipelineRun.id))
            .filter(models.PipelineRun.start_time < cutoff)
            .scalar()
            or 0
        )


# ---------------------------------------------------------------------------
# TaskRuns
# ---------------------------------------------------------------------------


def create_task_run(
    run_id: int,
    task_id: str,
    status: Union[str, PipelineRunStatus],
    start_time: datetime,
) -> models.TaskRun:
    with SessionLocal() as db:
        task_run = models.TaskRun(
            run_id=run_id,
            task_id=task_id,
            status=_status_value(status),
            start_time=start_time,
        )
        db.add(task_run)
        db.commit()
        db.refresh(task_run)
        return task_run


def update_task_run(
    task_run_id: int,
    status: Union[str, PipelineRunStatus],
    end_time: Optional[datetime] = None,
    duration: Optional[float] = None,
    error: Optional[str] = None,
) -> Optional[models.TaskRun]:
    with SessionLocal() as db:
        task_run = db.get(models.TaskRun, task_run_id)
        if task_run is None:
            return None

        task_run.status = _status_value(status)
        if end_time is not None:
            task_run.end_time = end_time
        if duration is not None:
            task_run.duration = duration
        if error is not None:
            task_run.error = error

        db.commit()
        db.refresh(task_run)
        return task_run


def get_task_runs(run_id: int) -> List[models.TaskRun]:
    with SessionLocal() as db:
        return (
            db.query(models.TaskRun)
            .filter(models.TaskRun.run_id == run_id)
            .order_by(models.TaskRun.id.asc())
            .all()
        )


# ---------------------------------------------------------------------------
# 统计
# ---------------------------------------------------------------------------


def _status_counts(db, since: datetime) -> Dict[str, int]:
    rows = (
        db.query(models.PipelineRun.status, func.count(models.PipelineRun.id))
        .filter(models.PipelineRun.start_time >= since)
        .group_by(models.PipelineRun.status)
        .all()
    )

    counts = {status.value: 0 for status in PipelineRunStatus}
    for status, count in rows:
        counts[status] = count
    return counts


def dashboard_summary() -> Dict[str, Any]:
    """仪表盘汇总：今日/近 7 天各状态计数 + 最近失败列表（边界按本地零点）。"""
    today_zero = _local_midnight()
    week_start = today_zero - timedelta(days=6)  # 含今日共 7 个自然日

    with SessionLocal() as db:
        today = _status_counts(db, today_zero)
        week = _status_counts(db, week_start)

        recent_failures = [
            _run_summary(run)
            for run in db.query(models.PipelineRun)
            .filter(models.PipelineRun.status == PipelineRunStatus.FAILED.value)
            .order_by(models.PipelineRun.id.desc())
            .limit(10)
            .all()
        ]

    return {
        "today": today,
        "week": week,
        "recent_failures": recent_failures,
    }


def pipeline_stats(pipeline_id: str, days: int = 90) -> Dict[str, Any]:
    """单 pipeline 统计：按日聚合 [{date,total,succeeded,failed,avg_duration}] + 最近 200 条 run 摘要。"""
    since = _local_midnight() - timedelta(days=days - 1)

    with SessionLocal() as db:
        date_col = func.date(models.PipelineRun.start_time)

        daily_rows = (
            db.query(
                date_col.label("date"),
                func.count(models.PipelineRun.id).label("total"),
                func.sum(
                    case(
                        (
                            models.PipelineRun.status
                            == PipelineRunStatus.SUCCEEDED.value,
                            1,
                        ),
                        else_=0,
                    )
                ).label("succeeded"),
                func.sum(
                    case(
                        (models.PipelineRun.status == PipelineRunStatus.FAILED.value, 1),
                        else_=0,
                    )
                ).label("failed"),
                func.sum(
                    case(
                        (
                            models.PipelineRun.status == PipelineRunStatus.SKIPPED.value,
                            1,
                        ),
                        else_=0,
                    )
                ).label("skipped"),
                func.avg(models.PipelineRun.duration).label("avg_duration"),
            )
            .filter(
                models.PipelineRun.pipeline_id == pipeline_id,
                models.PipelineRun.start_time >= since,
            )
            .group_by(date_col)
            .order_by(date_col.asc())
            .all()
        )

        daily = [
            {
                "date": str(row.date),
                "total": row.total,
                "succeeded": row.succeeded or 0,
                "failed": row.failed or 0,
                "skipped": row.skipped or 0,
                "avg_duration": (
                    round(row.avg_duration, 3) if row.avg_duration is not None else None
                ),
            }
            for row in daily_rows
        ]

        recent_runs = [
            _run_summary(run)
            for run in db.query(models.PipelineRun)
            .filter(models.PipelineRun.pipeline_id == pipeline_id)
            .order_by(models.PipelineRun.id.desc())
            .limit(200)
            .all()
        ]

    return {"daily": daily, "runs": recent_runs}


# ---------------------------------------------------------------------------
# JobOverrides（暂停 / 禁用）
# ---------------------------------------------------------------------------


def set_override(
    pipeline_id: str, trigger_id: str = "", resume_at: Optional[datetime] = None
) -> None:
    """写入暂停/禁用状态（行存在即暂停；幂等，重复暂停会刷新 resume_at）。"""
    with SessionLocal() as db:
        exists = (
            db.query(models.JobOverride)
            .filter(
                models.JobOverride.pipeline_id == pipeline_id,
                models.JobOverride.trigger_id == trigger_id,
            )
            .first()
        )

        if exists is None:
            db.add(
                models.JobOverride(
                    pipeline_id=pipeline_id,
                    trigger_id=trigger_id,
                    created_at=datetime.now(),
                    resume_at=resume_at,
                )
            )
        else:
            exists.resume_at = resume_at
        db.commit()


def clear_override(pipeline_id: str, trigger_id: str = "") -> None:
    with SessionLocal() as db:
        db.query(models.JobOverride).filter(
            models.JobOverride.pipeline_id == pipeline_id,
            models.JobOverride.trigger_id == trigger_id,
        ).delete(synchronize_session=False)
        db.commit()


def is_pipeline_paused(pipeline_id: str) -> bool:
    return get_pipeline_override(pipeline_id) is not None


def get_pipeline_override(pipeline_id: str) -> Optional[models.JobOverride]:
    """pipeline 级暂停行（含 resume_at），未暂停返回 None。"""
    with SessionLocal() as db:
        return (
            db.query(models.JobOverride)
            .filter(
                models.JobOverride.pipeline_id == pipeline_id,
                models.JobOverride.trigger_id == "",
            )
            .first()
        )


def is_trigger_disabled(pipeline_id: str, trigger_id: str) -> bool:
    with SessionLocal() as db:
        return (
            db.query(models.JobOverride)
            .filter(
                models.JobOverride.pipeline_id == pipeline_id,
                models.JobOverride.trigger_id == trigger_id,
            )
            .first()
            is not None
        )


def list_overrides() -> List[models.JobOverride]:
    with SessionLocal() as db:
        return (
            db.query(models.JobOverride).order_by(models.JobOverride.id.asc()).all()
        )


# ---------------------------------------------------------------------------
# NotificationRules
# ---------------------------------------------------------------------------

_RULE_COLUMN_NAMES = (
    "name",
    "events",
    "pipeline_pattern",
    "webhook_url",
    "template",
    "mentioned_list",
    "channel",
    "recipients",
    "enabled",
    "source",
)


def _rule_model_fields(
    data: Union[Dict[str, Any], NotificationRuleSchema]
) -> Dict[str, Any]:
    """把 dict / NotificationRuleSchema 规范化为 NotificationRule 的字段 dict。"""
    if isinstance(data, NotificationRuleSchema):
        fields = data.model_dump()
    else:
        fields = dict(data)

    fields = {key: value for key, value in fields.items() if key in _RULE_COLUMN_NAMES}

    if "events" in fields:
        fields["events"] = json.dumps(fields.get("events") or [], ensure_ascii=False)

    if "mentioned_list" in fields:
        fields["mentioned_list"] = json.dumps(
            fields.get("mentioned_list") or [], ensure_ascii=False
        )

    if "recipients" in fields:
        fields["recipients"] = json.dumps(
            fields.get("recipients") or [], ensure_ascii=False
        )

    fields.setdefault("source", "ui")
    return fields


def list_rules_db() -> List[models.NotificationRule]:
    with SessionLocal() as db:
        return (
            db.query(models.NotificationRule)
            .order_by(models.NotificationRule.id.asc())
            .all()
        )


def create_rule(
    data: Union[Dict[str, Any], NotificationRuleSchema]
) -> models.NotificationRule:
    fields = _rule_model_fields(data)

    with SessionLocal() as db:
        rule = models.NotificationRule(**fields)
        db.add(rule)
        db.commit()
        db.refresh(rule)
        return rule


def update_rule(
    rule_id: int, data: Union[Dict[str, Any], NotificationRuleSchema]
) -> Optional[models.NotificationRule]:
    fields = _rule_model_fields(data)

    with SessionLocal() as db:
        rule = db.get(models.NotificationRule, rule_id)
        if rule is None:
            return None

        for key, value in fields.items():
            setattr(rule, key, value)

        db.commit()
        db.refresh(rule)
        return rule


def delete_rule(rule_id: int) -> bool:
    with SessionLocal() as db:
        deleted = (
            db.query(models.NotificationRule)
            .filter(models.NotificationRule.id == rule_id)
            .delete(synchronize_session=False)
        )
        db.commit()
        return deleted > 0


# ---------------------------------------------------------------------------
# WebhookRobots（企业微信群机器人注册表）
# ---------------------------------------------------------------------------


def list_robots() -> List[models.WebhookRobot]:
    with SessionLocal() as db:
        return db.query(models.WebhookRobot).order_by(models.WebhookRobot.name.asc()).all()


def get_robot_by_name(name: str) -> Optional[models.WebhookRobot]:
    with SessionLocal() as db:
        return db.query(models.WebhookRobot).filter(models.WebhookRobot.name == name).first()


def upsert_robot(
    name: str, url: str, note: str = ""
) -> Tuple[models.WebhookRobot, bool]:
    """按名 upsert 机器人，返回 (robot, created)。导入 webhooks.yaml 等场景复用。"""
    with SessionLocal() as db:
        robot = db.query(models.WebhookRobot).filter(models.WebhookRobot.name == name).first()
        created = robot is None
        if robot is None:
            robot = models.WebhookRobot(name=name, url=url, note=note)
            db.add(robot)
        else:
            robot.url = url
            if note:
                robot.note = note
        db.commit()
        db.refresh(robot)
        return robot, created


def update_robot(
    robot_id: int, name: str, url: str, note: str = ""
) -> Optional[models.WebhookRobot]:
    """按 id 更新机器人（字段全量覆盖，支持改名与清空备注）。"""
    with SessionLocal() as db:
        robot = db.get(models.WebhookRobot, robot_id)
        if robot is None:
            return None
        robot.name = name
        robot.url = url
        robot.note = note
        db.commit()
        db.refresh(robot)
        return robot


def delete_robot(robot_id: int) -> bool:
    with SessionLocal() as db:
        deleted = (
            db.query(models.WebhookRobot)
            .filter(models.WebhookRobot.id == robot_id)
            .delete(synchronize_session=False)
        )
        db.commit()
        return deleted > 0


# ---------------------------------------------------------------------------
# AppSettings（运行时键值设置）
# ---------------------------------------------------------------------------

SETTING_RETENTION_DAYS = "retention_days"
SETTING_DISPLAY_TZ = "display_tz"
SETTING_EXPECTED_UTC_OFFSET = "expected_utc_offset"
SETTING_ALLOWED_ORIGINS = "allowed_origins"
SETTING_AUTH_CONFIG = "auth_config"
SETTING_SMTP_CONFIG = "smtp_config"
SETTING_BASE_URL = "base_url"
SETTING_LEARNED_ORIGIN = "learned_origin"


def get_setting(key: str) -> Optional[str]:
    with SessionLocal() as db:
        row = db.get(models.AppSetting, key)
        return row.value if row is not None else None


def set_setting(key: str, value: str) -> None:
    """写入设置（upsert）。"""
    with SessionLocal() as db:
        row = db.get(models.AppSetting, key)
        if row is None:
            db.add(models.AppSetting(key=key, value=value, updated_at=datetime.now()))
        else:
            row.value = value
            row.updated_at = datetime.now()
        db.commit()


def get_retention_days() -> int:
    """动态保留天数：DB app_settings 优先，回落 yaml/env 默认。0 或负数 = 不清理。"""
    raw = get_setting(SETTING_RETENTION_DAYS)
    if raw is not None:
        try:
            return int(raw)
        except (TypeError, ValueError):
            pass  # 脏数据回落默认
    return settings.retention_days


def get_expected_utc_offset() -> str:
    """动态时区校验偏移：DB 优先，回落 yaml/env 默认。空串 = 关闭检测。

    DB 不可读时（如首次启动建库前）静默回落默认，保证启动链路不中断。
    """
    try:
        raw = get_setting(SETTING_EXPECTED_UTC_OFFSET)
    except Exception:
        raw = None
    if raw is not None:
        return raw
    return settings.expected_utc_offset


def get_allowed_origins() -> List[str]:
    """动态 CORS 允许来源：DB 优先（JSON 数组），回落 yaml/env 默认。"""
    try:
        raw = get_setting(SETTING_ALLOWED_ORIGINS)
    except Exception:
        raw = None
    if raw is not None:
        try:
            data = json.loads(raw)
            if isinstance(data, list):
                return [str(item) for item in data]
        except (TypeError, ValueError):
            pass  # 脏数据回落默认
    return list(settings.allowed_origins)


def _normalize_origin(raw: str) -> str:
    """规范化站点 origin：仅保留 http(s)://host[:port]，非法/本机/污染值返回空串。

    只接受 http/https 绝对地址；拒绝带路径、query、fragment 与用户信息；
    本机回环地址（localhost / 127.0.0.0/8 / 0.0.0.0 / ::1）不记录，避免
    用本机访问把通知链接写坏。
    """
    value = (raw or "").strip()
    if not value:
        return ""
    try:
        parsed = urlsplit(value)
    except ValueError:
        return ""
    if parsed.scheme.lower() not in ("http", "https"):
        return ""
    if not parsed.netloc or parsed.username or parsed.password:
        return ""
    if parsed.query or parsed.fragment or parsed.path not in ("", "/"):
        return ""
    host = (parsed.hostname or "").lower()
    if not host:
        return ""
    if (
        host == "localhost"
        or host == "0.0.0.0"
        or host == "::1"
        or host.startswith("127.")
    ):
        return ""
    return f"{parsed.scheme.lower()}://{parsed.netloc}"


def get_base_url() -> str:
    """手工配置的通知站点基地址（DB app_settings，可选覆盖）。

    允许带路径前缀（如 http://host/flowdeck），仅拒绝非 http(s)、无主机、
    带 query/fragment 的值；未配置或非法时返回空串，回落到自动推断值。
    """
    try:
        raw = get_setting(SETTING_BASE_URL)
    except Exception:
        raw = None

    value = (raw or "").strip().rstrip("/")
    if not value:
        return ""
    try:
        parsed = urlsplit(value)
    except ValueError:
        return ""
    if (
        parsed.scheme.lower() not in ("http", "https")
        or not parsed.netloc
        or parsed.query
        or parsed.fragment
    ):
        return ""
    return value


# 自动学到的 origin 缓存：避免每个请求都读库，也避免相同值反复写库。
# 进程内单例；多进程部署时各进程仅在值变化时写一次，不会刷爆库。
_learned_lock = threading.Lock()
_learned_cache = ""
_learned_loaded = False


def _get_learned_cached() -> str:
    """读取缓存中的自动 origin；首次调用从 DB 加载并校验（调用方需持锁）。"""
    global _learned_cache, _learned_loaded

    if not _learned_loaded:
        try:
            raw = get_setting(SETTING_LEARNED_ORIGIN)
        except Exception:
            raw = None
        _learned_cache = _normalize_origin(raw or "")
        _learned_loaded = True
    return _learned_cache


def get_learned_origin() -> str:
    """自动学到的站点 origin；未学到时返回空串。"""
    with _learned_lock:
        return _get_learned_cached()


def record_learned_origin(raw: str) -> str:
    """记录最近一次访问的站点 origin，返回最终生效的自动值。

    - 非法/本机地址直接忽略（不写库）；
    - 与缓存相同则不写库；
    - 加锁串行化「比较 + 写入」，避免并发请求重复写。
    """
    global _learned_cache, _learned_loaded

    origin = _normalize_origin(raw)
    if not origin:
        return ""

    with _learned_lock:
        current = _get_learned_cached()
        if origin == current:
            return current
        try:
            set_setting(SETTING_LEARNED_ORIGIN, origin)
        except Exception:
            # 学习失败不影响请求本身，保留旧值等下次再试
            return current
        _learned_cache = origin
        _learned_loaded = True
        return origin


def get_effective_base_url() -> str:
    """通知链接最终使用的基地址：手工配置 > 自动推断 > 空串（相对路径）。"""
    manual = get_base_url()
    if manual:
        return manual
    return get_learned_origin()


def get_base_url_source() -> str:
    """生效地址来源：manual（手工指定）/ auto（自动推断）/ none（未确定）。"""
    if get_base_url():
        return "manual"
    if get_learned_origin():
        return "auto"
    return "none"


def get_auth_config() -> Optional[Dict[str, Any]]:
    """DB 中的 Basic 认证配置（{enabled, username, password}）；未设置返回 None。

    与 yaml settings.auth 的优先级由调用方决定（DB 优先）。
    """
    try:
        raw = get_setting(SETTING_AUTH_CONFIG)
    except Exception:
        return None
    if raw is None:
        return None
    try:
        data = json.loads(raw)
    except (TypeError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def get_smtp_config() -> Optional[Dict[str, Any]]:
    """DB 中的 SMTP 配置；「已启用且必填项齐全」才返回 dict，否则 None。

    返回结构：{enabled, host, port, security, username, password, from_addr}。
    email 通知渠道以此为总开关（设置页未配置 = 功能不存在）。
    """
    try:
        raw = get_setting(SETTING_SMTP_CONFIG)
    except Exception:
        return None
    if raw is None:
        return None
    try:
        data = json.loads(raw)
    except (TypeError, ValueError):
        return None
    if not isinstance(data, dict) or not data.get("enabled"):
        return None
    if not (data.get("host") and data.get("from_addr")):
        return None
    return data


# ---------------------------------------------------------------------------
# UIPipelines（界面定义的 sql/procedure/http/python 任务）
# ---------------------------------------------------------------------------

_UI_PIPELINE_FIELDS = (
    "name",
    "description",
    "task_type",
    "sql_text",
    "params_json",
    "datasource",
    "credential",
    "request_json",
    "param_defs_json",
    "cron",
    "schedule_json",
    "timeout_seconds",
    "retries",
    "retry_delay",
    "concurrency",
    "enabled",
    "notify_enabled",
    "notify_webhook",
    "notify_format",
    "notify_template",
    "notify_empty_policy",
    "notify_image_enabled",
)


def list_ui_pipelines() -> List[models.UIPipeline]:
    with SessionLocal() as db:
        return (
            db.query(models.UIPipeline)
            .order_by(models.UIPipeline.id.asc())
            .all()
        )


def get_ui_pipeline(pipeline_id: str) -> Optional[models.UIPipeline]:
    with SessionLocal() as db:
        return db.get(models.UIPipeline, pipeline_id)


def create_ui_pipeline(fields: Dict[str, Any]) -> models.UIPipeline:
    pipeline_id = fields["id"]
    fields = {k: v for k, v in fields.items() if k in _UI_PIPELINE_FIELDS}
    with SessionLocal() as db:
        row = models.UIPipeline(id=pipeline_id, **fields)
        db.add(row)
        db.commit()
        db.refresh(row)
        return row


def update_ui_pipeline(
    pipeline_id: str, fields: Dict[str, Any]
) -> Optional[models.UIPipeline]:
    fields = {k: v for k, v in fields.items() if k in _UI_PIPELINE_FIELDS}
    with SessionLocal() as db:
        row = db.get(models.UIPipeline, pipeline_id)
        if row is None:
            return None
        for key, value in fields.items():
            setattr(row, key, value)
        row.updated_at = datetime.now()
        db.commit()
        db.refresh(row)
        return row


def delete_ui_pipeline(pipeline_id: str) -> bool:
    with SessionLocal() as db:
        deleted = (
            db.query(models.UIPipeline)
            .filter(models.UIPipeline.id == pipeline_id)
            .delete(synchronize_session=False)
        )
        db.commit()
        return deleted > 0


# ---------------------------------------------------------------------------
# ScheduleExceptions（停机日历：指定日期区间跳过定时触发）
# ---------------------------------------------------------------------------


def list_schedule_exceptions() -> List[models.ScheduleException]:
    with SessionLocal() as db:
        return (
            db.query(models.ScheduleException)
            .order_by(models.ScheduleException.start_date.desc(), models.ScheduleException.id.desc())
            .all()
        )


def get_schedule_exception(exception_id: int) -> Optional[models.ScheduleException]:
    with SessionLocal() as db:
        return db.get(models.ScheduleException, exception_id)


def create_schedule_exception(fields: Dict[str, Any]) -> models.ScheduleException:
    with SessionLocal() as db:
        row = models.ScheduleException(**fields)
        db.add(row)
        db.commit()
        db.refresh(row)
        return row


def update_schedule_exception(
    exception_id: int, fields: Dict[str, Any]
) -> Optional[models.ScheduleException]:
    with SessionLocal() as db:
        row = db.get(models.ScheduleException, exception_id)
        if row is None:
            return None
        for key, value in fields.items():
            setattr(row, key, value)
        db.commit()
        db.refresh(row)
        return row


def delete_schedule_exception(exception_id: int) -> bool:
    with SessionLocal() as db:
        deleted = (
            db.query(models.ScheduleException)
            .filter(models.ScheduleException.id == exception_id)
            .delete(synchronize_session=False)
        )
        db.commit()
        return deleted > 0


def find_downtime_exception(
    pipeline_id: str, day
) -> Optional[models.ScheduleException]:
    """查某任务在某天是否落在停机日区间内，命中返回第一条（区间最早创建优先）。

    scope=all 直接命中；scope=selected 时按 pipeline_ids JSON 列表判断。
    无命中返回 None（含当天无任何停机记录的情况）。
    """
    with SessionLocal() as db:
        rows = (
            db.query(models.ScheduleException)
            .filter(
                models.ScheduleException.start_date <= day,
                models.ScheduleException.end_date >= day,
            )
            .order_by(models.ScheduleException.start_date)
            .all()
        )

    for row in rows:
        if row.scope == "selected":
            try:
                ids = json.loads(row.pipeline_ids) if row.pipeline_ids else []
            except (TypeError, ValueError):
                ids = []
            if pipeline_id not in ids:
                continue
        return row
    return None
