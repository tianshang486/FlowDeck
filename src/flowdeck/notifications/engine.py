"""通知引擎：规则合并（yaml + DB）、事件匹配与异步投递、missed 巡检。

emit 全部 fire-and-forget：内部 spawn asyncio task，任何失败只记 warning，
绝不影响主流程。

防环说明：config.py 顶层 import notifications.rules，会先执行本包的
__init__；因此本模块**不得**在模块顶层 import flowdeck.config /
flowdeck.database，相关导入一律延迟到函数内；``run_missed_patrol``
对 orchestrator 同样函数内延迟 import（engine 被 executor/orchestrator
调用，反向引用必须延迟），确保 ``import flowdeck`` 及任意子模块导入无环。
"""

import asyncio
import json
import logging
import re
from datetime import datetime, timedelta
from typing import Any, Coroutine, Dict, List

import httpx

from flowdeck.notifications.rules import NotificationRuleSchema
from flowdeck.notifications.templates import render_payload

_logger = logging.getLogger(__name__)

# 回看窗口 65 分钟（> 1 小时），容忍巡检 job 本身几分钟的延迟
MISSED_PATROL_WINDOW_MINUTES = 65
_MAX_EXPECTED_FIRES = 10_000

# 保持 fire-and-forget task 的强引用，防止 task 被 GC 中途消失
_pending_tasks: set = set()


def _spawn(coro: Coroutine) -> None:
    """安全地 create_task；无运行中的事件循环时丢弃并记日志。"""
    try:
        task = asyncio.create_task(coro)
    except RuntimeError:
        _logger.warning("No running event loop, notification dropped")
        coro.close()
        return

    _pending_tasks.add(task)
    task.add_done_callback(_pending_tasks.discard)


async def _send(webhook_url: str, payload: Dict[str, Any]) -> None:
    """POST 到 webhook；任何异常只记 warning。"""
    try:
        async with httpx.AsyncClient() as client:
            response = await client.post(webhook_url, json=payload, timeout=10)
            if response.status_code >= 300:
                _logger.warning(
                    "Notification webhook %s returned HTTP %s",
                    webhook_url,
                    response.status_code,
                )
    except Exception:
        _logger.warning("Failed to send notification to %s", webhook_url, exc_info=True)


def _db_rules() -> List[NotificationRuleSchema]:
    """DB 规则 → NotificationRuleSchema（坏行跳过并记日志）。"""
    from flowdeck.database import repository

    rules: List[NotificationRuleSchema] = []
    for row in repository.list_rules_db():
        try:
            events = json.loads(row.events) if row.events else []
            rules.append(
                NotificationRuleSchema(
                    name=row.name,
                    events=events,
                    pipeline_pattern=row.pipeline_pattern or "",
                    webhook_url=row.webhook_url,
                    template=row.template or "json",
                    enabled=row.enabled,
                )
            )
        except Exception:
            _logger.warning(
                "Skipping invalid notification rule %s (%s)",
                row.id,
                row.name,
                exc_info=True,
            )
    return rules


class RuleManager:
    """规则来源：settings.notifications（source="yaml"）+ repository DB 规则。"""

    def list_rules(self) -> List[Dict[str, Any]]:
        """合并 yaml 与 DB 规则（dict 形式，含 id/source 供 UI/API 使用）。"""
        from flowdeck.config import settings

        rules: List[Dict[str, Any]] = []

        for rule in settings.notifications:
            rules.append({**rule.model_dump(), "id": None, "source": "yaml"})

        from flowdeck.database import repository

        for row in repository.list_rules_db():
            try:
                events = json.loads(row.events) if row.events else []
                mentioned_list = (
                    json.loads(row.mentioned_list) if row.mentioned_list else []
                )
                NotificationRuleSchema(
                    name=row.name,
                    events=events,
                    pipeline_pattern=row.pipeline_pattern or "",
                    webhook_url=row.webhook_url,
                    template=row.template or "json",
                    mentioned_list=mentioned_list,
                    enabled=row.enabled,
                )
            except Exception:
                _logger.warning(
                    "Skipping invalid notification rule %s (%s)",
                    row.id,
                    row.name,
                    exc_info=True,
                )
                continue

            rules.append(
                {
                    "id": row.id,
                    "name": row.name,
                    "events": events,
                    "pipeline_pattern": row.pipeline_pattern or "",
                    "webhook_url": row.webhook_url,
                    "template": row.template or "json",
                    "mentioned_list": mentioned_list,
                    "enabled": row.enabled,
                    "source": row.source or "ui",
                }
            )

        return rules

    def _matching_rules(self, event: str, pipeline_id: str) -> List[NotificationRuleSchema]:
        """enabled 且 events 命中且 pipeline_pattern 正则 fullmatch（空串匹配全部）。"""
        from flowdeck.config import settings

        candidates: List[NotificationRuleSchema] = (
            list(settings.notifications) + _db_rules()
        )

        matched: List[NotificationRuleSchema] = []
        for rule in candidates:
            if not rule.enabled:
                continue
            if event not in rule.events:
                continue

            pattern = rule.pipeline_pattern or ""
            if pattern:
                try:
                    if not re.fullmatch(pattern, pipeline_id):
                        continue
                except re.error:
                    _logger.warning(
                        "Invalid pipeline_pattern %r in rule %s, skipped",
                        pattern,
                        rule.name,
                    )
                    continue

            matched.append(rule)

        return matched

    # ------------------------------------------------------------------
    # 事件入口
    # ------------------------------------------------------------------

    def emit_run_event(self, event: str, run, pipeline, trigger=None) -> None:
        """run 结束事件（succeeded/failed/timeout），异步分发到匹配规则。"""
        context = {
            "pipeline_id": run.pipeline_id,
            "pipeline_name": pipeline.name if pipeline is not None else None,
            "trigger_id": run.trigger_id,
            "trigger_name": trigger.name if trigger is not None else None,
            "run_id": run.id,
            "status": run.status,
            "start_time": run.start_time,
            "duration_seconds": run.duration,
            "error": run.error,
        }
        self._emit(event, context)

    def emit_custom(self, event: str, context: dict) -> None:
        """自定义事件（missed 巡检等，run 可能为 None）。"""
        context = dict(context)
        context.setdefault("status", event)
        self._emit(event, context)

    def _emit(self, event: str, context: dict) -> None:
        try:
            rules = self._matching_rules(event, context.get("pipeline_id") or "")
        except Exception:
            _logger.warning("Failed to match notification rules", exc_info=True)
            return

        for rule in rules:
            try:
                payload = render_payload(rule, event, context)
            except Exception:
                _logger.warning(
                    "Failed to render notification payload for rule %s",
                    rule.name,
                    exc_info=True,
                )
                continue

            _spawn(_send(rule.webhook_url, payload))


def _count_expected_fires(schedule, window_start: datetime, now: datetime) -> int:
    """迭代 trigger 的 get_next_fire_time，统计 (window_start, now] 内预期触发次数。

    APScheduler trigger 返回带本地时区的 aware datetime，
    window_start / now 也必须是 aware（本地时区）。
    """
    count = 0
    fire_time = schedule.get_next_fire_time(None, window_start)

    while fire_time is not None and fire_time <= now and count < _MAX_EXPECTED_FIRES:
        count += 1
        fire_time = schedule.get_next_fire_time(fire_time, fire_time)

    return count


async def run_missed_patrol() -> None:
    """每小时（minute=10）巡检：每个活跃 trigger，回看 65 分钟窗口，
    预期触发数 > 实际 run 数 → emit missed 事件。
    """
    from flowdeck.database import repository
    from flowdeck.orchestrator import orchestrator

    try:
        now_naive = datetime.now()
        window_start_naive = now_naive - timedelta(
            minutes=MISSED_PATROL_WINDOW_MINUTES
        )
        now_aware = now_naive.astimezone()
        window_start_aware = window_start_naive.astimezone()

        for job_id, (pipeline, trigger) in list(orchestrator._all_triggers.items()):
            try:
                if trigger.paused:
                    # 代码级暂停：从未进调度器，不参与巡检
                    continue
                if repository.is_pipeline_paused(pipeline.id):
                    continue
                if repository.is_trigger_disabled(pipeline.id, trigger.id):
                    continue

                expected = _count_expected_fires(
                    trigger.schedule, window_start_aware, now_aware
                )
                actual = repository.count_runs_in_window(
                    pipeline.id, trigger.id, window_start_naive, now_naive
                )

                if expected > actual:
                    _logger.warning(
                        "Missed runs: pipeline=%s trigger=%s expected=%d actual=%d "
                        "in window (%s, %s]",
                        pipeline.id,
                        trigger.id,
                        expected,
                        actual,
                        window_start_naive,
                        now_naive,
                    )
                    notification_manager.emit_custom(
                        "missed",
                        {
                            "pipeline_id": pipeline.id,
                            "pipeline_name": pipeline.name,
                            "trigger_id": trigger.id,
                            "trigger_name": trigger.name,
                            "expected_count": expected,
                            "actual_count": actual,
                            "window_start": window_start_naive.strftime(
                                "%Y-%m-%d %H:%M:%S"
                            ),
                            "window_end": now_naive.strftime("%Y-%m-%d %H:%M:%S"),
                            "status": "missed",
                            "detail": (
                                f"过去 {MISSED_PATROL_WINDOW_MINUTES} 分钟窗口内"
                                f"预期运行 {expected} 次，实际 {actual} 次"
                            ),
                        },
                    )
            except Exception:
                _logger.warning("Missed patrol failed for %s", job_id, exc_info=True)
    except Exception:
        _logger.error("Missed patrol job failed", exc_info=True)


notification_manager = RuleManager()
