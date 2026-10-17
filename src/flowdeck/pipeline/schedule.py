"""调度配置 → APScheduler 触发器列表的统一构建器。

yaml 任务（sql_jobs.yaml）与 UI 任务共用同一份解析逻辑，支持的 ``schedule``
配置形态：

- ``None`` / 空串：无定时触发（纯手动）；
- ``"0 7 * * *"``：5 段式 cron 表达式（单个）；
- ``["0 7 * * *", "30 8 * * *"]``：cron 表达式列表（多个时刻各注册一个触发器）；
- ``{"type": "cron", "cron": ...}``：cron，值支持字符串 / 字符串列表 /
  CronTrigger 字段参数（如 ``{"hour": 7, "minute": 50}``）；
- ``{"type": "interval", ...}``：间隔触发，参数直接透传 IntervalTrigger
  （如 ``{"hours": 2}``、``{"minutes": 30}``）；
- ``{"type": "date", "run_at": "2026-10-20 09:00:00"}``：一次性定时触发。

配置不合法时抛 ValueError（API 层转 422；启动加载层记日志跳过）。
"""

import logging
from datetime import datetime
from typing import Any, Dict, List, Union

from apscheduler.triggers.cron import CronTrigger
from apscheduler.triggers.date import DateTrigger
from apscheduler.triggers.interval import IntervalTrigger

from .trigger import Trigger

_logger = logging.getLogger(__name__)

ScheduleConfig = Union[str, List[str], Dict[str, Any], None]


def _build_single(schedule: Dict[str, Any]):
    """按 type 字段构建单个 APScheduler 触发器。"""
    trigger_type = schedule.get("type", "cron")

    if trigger_type == "cron":
        cron = schedule.get("cron")
        if cron is not None:
            # 5 段式表达式：字符串或列表
            if isinstance(cron, str):
                return CronTrigger.from_crontab(cron.strip())
            if isinstance(cron, (list, tuple)):
                raise ValueError(
                    "cron 列表请在 build_schedule_triggers 顶层展开，"
                    "单个触发器只接受一个表达式"
                )
            raise ValueError(f"cron 配置无效: {cron!r}")
        # CronTrigger 字段参数（hour/minute/day/...）
        fields = {k: v for k, v in schedule.items() if k != "type"}
        if not fields:
            raise ValueError("cron 触发器缺少表达式或字段参数（如 hour/minute）")
        return CronTrigger(**fields)

    if trigger_type == "interval":
        fields = {k: v for k, v in schedule.items() if k != "type"}
        if not fields:
            raise ValueError("interval 触发器缺少间隔参数（weeks/days/hours/minutes/seconds）")
        return IntervalTrigger(**fields)

    if trigger_type == "date":
        run_at = schedule.get("run_at")
        if not run_at:
            raise ValueError("date 触发器缺少 run_at（一次性执行时间）")
        if isinstance(run_at, datetime):
            return DateTrigger(run_date=run_at)
        run_date = datetime.fromisoformat(str(run_at).strip())
        return DateTrigger(run_date=run_date)

    raise ValueError(f"不支持的调度类型 `{trigger_type}`（应为 cron / interval / date）")


def build_schedule_triggers(
    schedule: ScheduleConfig,
    base_id: str,
    name: str = "",
) -> List[Trigger]:
    """调度配置 → Trigger 列表（多个时刻/多个表达式各一个独立触发器）。

    - 触发器 id：单个为 ``{base_id}_trigger``，多个为 ``{base_id}_trigger_{n}``；
    - ``name`` 为空时由 Trigger 默认生成。
    """
    if schedule is None:
        return []
    if isinstance(schedule, str):
        schedule = schedule.strip()
        if not schedule:
            return []
        schedule = {"type": "cron", "cron": schedule}
    elif isinstance(schedule, (list, tuple)):
        items = [s for s in schedule if str(s).strip()]
        if not items:
            return []
        schedule = {"type": "cron", "cron": list(items)}

    if not isinstance(schedule, dict):
        raise ValueError(f"调度配置无效: {schedule!r}")

    # cron 列表 → 多个独立触发器
    schedules: List[Dict[str, Any]] = []
    if schedule.get("type", "cron") == "cron" and isinstance(schedule.get("cron"), (list, tuple)):
        exprs = [str(e).strip() for e in schedule["cron"] if str(e).strip()]
        if not exprs:
            raise ValueError("cron 列表不能为空")
        schedules = [{"type": "cron", "cron": expr} for expr in exprs]
    else:
        schedules = [schedule]

    triggers: List[Trigger] = []
    for i, item in enumerate(schedules):
        try:
            aps_trigger = _build_single(item)
        except ValueError:
            raise
        except Exception as exc:
            raise ValueError(f"调度配置无效: {exc}") from exc

        if len(schedules) > 1:
            trigger_id = f"{base_id}_trigger_{i + 1}"
        else:
            trigger_id = f"{base_id}_trigger"
        triggers.append(
            Trigger(id=trigger_id, name=name or None, schedule=aps_trigger)
        )
    return triggers
