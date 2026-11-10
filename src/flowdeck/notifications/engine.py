"""通知引擎：规则来源 DB、事件匹配与异步投递、missed 巡检。

emit 全部 fire-and-forget：内部 spawn asyncio task，任何失败只记 warning，
绝不影响主流程。

防环说明：本模块被 executor/orchestrator 引用，反向 import
flowdeck.config / flowdeck.database 必须延迟到函数内；
``run_missed_patrol`` 对 orchestrator 同样函数内延迟 import，
确保 ``import flowdeck`` 及任意子模块导入无环。
"""

import asyncio
import json
import logging
import re
import threading
from datetime import datetime, timedelta
from typing import Any, Coroutine, Dict, List

import httpx

from flowdeck.notifications.rules import NotificationRuleSchema
from flowdeck.notifications.templates import render_email, render_payload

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


async def _send_many(webhook_url: str, payloads: list) -> None:
    """按顺序逐条投递（图片需先于正文到达，避免「见上图」出现在图之前）。"""
    async with httpx.AsyncClient() as client:
        for payload in payloads:
            try:
                response = await client.post(webhook_url, json=payload, timeout=10)
                if response.status_code >= 300:
                    _logger.warning(
                        "Notification webhook %s returned HTTP %s",
                        webhook_url,
                        response.status_code,
                    )
            except Exception:
                _logger.warning(
                    "Failed to send notification to %s", webhook_url, exc_info=True
                )


def send_webhook(webhook_url: str, payload: Dict[str, Any]) -> None:
    """fire-and-forget 投递单条 webhook（任务结果直发等场景复用，失败只记 warning）。

    有运行中的事件循环（正常调度）时走 create_task；无循环的同步上下文
    （脚本 / 测试 / CLI）退化为后台线程自建 loop，仍然不阻塞调用方。
    """

    def _run_in_thread() -> None:
        asyncio.run(_send(webhook_url, payload))

    try:
        asyncio.get_running_loop()
    except RuntimeError:
        threading.Thread(target=_run_in_thread, daemon=True).start()
        return
    _spawn(_send(webhook_url, payload))


def send_webhooks(webhook_url: str, payloads: list) -> None:
    """fire-and-forget 投递多条 webhook，保证发送顺序（图片在前、正文在后）。"""
    payloads = [item for item in payloads if item]
    if not payloads:
        return

    def _run_in_thread() -> None:
        asyncio.run(_send_many(webhook_url, payloads))

    try:
        asyncio.get_running_loop()
    except RuntimeError:
        threading.Thread(target=_run_in_thread, daemon=True).start()
        return
    _spawn(_send_many(webhook_url, payloads))


def _row_to_schema(row) -> NotificationRuleSchema:
    """DB 规则行 → NotificationRuleSchema（解析失败抛异常由调用方处理）。"""
    events = json.loads(row.events) if row.events else []
    mentioned_list = json.loads(row.mentioned_list) if row.mentioned_list else []
    recipients = json.loads(row.recipients) if getattr(row, "recipients", None) else []
    return NotificationRuleSchema(
        name=row.name,
        events=events,
        pipeline_pattern=row.pipeline_pattern or "",
        webhook_url=row.webhook_url or "",
        template=row.template or "json",
        mentioned_list=mentioned_list,
        channel=getattr(row, "channel", None) or "webhook",
        recipients=recipients,
        enabled=row.enabled,
    )


async def _dispatch_email(rule: NotificationRuleSchema, event: str, context: dict) -> None:
    """email 渠道投递：SMTP 未配置时跳过并记 warning（配置门控）。"""
    from flowdeck.database import repository
    from flowdeck.notifications.email_sender import send_email

    cfg = repository.get_smtp_config()
    if cfg is None:
        _logger.warning(
            "Email notification channel is not enabled (configure SMTP in "
            "settings); rule %s skipped",
            rule.name,
        )
        return

    recipients = [r for r in (rule.recipients or []) if r]
    if not recipients:
        _logger.warning("Email rule %s has no recipients, skipped", rule.name)
        return

    subject, body = render_email(rule, event, context)
    await send_email(cfg, recipients, subject, body)


def _db_rules() -> List[NotificationRuleSchema]:
    """DB 规则 → NotificationRuleSchema（坏行跳过并记日志）。"""
    from flowdeck.database import repository

    rules: List[NotificationRuleSchema] = []
    for row in repository.list_rules_db():
        try:
            rules.append(_row_to_schema(row))
        except Exception:
            _logger.warning(
                "Skipping invalid notification rule %s (%s)",
                row.id,
                row.name,
                exc_info=True,
            )
    return rules


class RuleManager:
    """规则来源：repository DB 规则（UI/API 创建，即时生效）。"""

    def list_rules(self) -> List[Dict[str, Any]]:
        """DB 规则列表（dict 形式，含 id/source 供 UI/API 使用）。"""
        from flowdeck.database import repository

        rules: List[Dict[str, Any]] = []

        for row in repository.list_rules_db():
            try:
                rule = _row_to_schema(row)
            except Exception:
                _logger.warning(
                    "Skipping invalid notification rule %s (%s)",
                    row.id,
                    row.name,
                    exc_info=True,
                )
                continue

            rules.append(
                {**rule.model_dump(), "id": row.id, "source": row.source or "ui"}
            )

        return rules

    def _matching_rules(self, event: str, pipeline_id: str) -> List[NotificationRuleSchema]:
        """enabled 且 events 命中且 pipeline_pattern 正则 fullmatch（空串匹配全部）。"""
        candidates: List[NotificationRuleSchema] = _db_rules()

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
        """run 结束事件（succeeded/failed/timeout/skipped），异步分发到匹配规则。

        通知内容附带该次运行的详情链接：基地址取 DB 设置项 base_url，
        未配置时 run_url 退化为相对路径（由模板显式提示，不生成错误链接）。
        失败/超时事件额外定位首个失败任务。
        """
        from flowdeck.database import repository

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

        if run.id is not None:
            base_url = repository.get_effective_base_url()
            context["base_url"] = base_url
            context["run_url"] = (
                f"{base_url}/runs/{run.id}" if base_url else f"/runs/{run.id}"
            )

        if event in ("failed", "timeout"):
            try:
                failed_task = repository.get_first_failed_task(run.id)
            except Exception:
                failed_task = None
            if failed_task is not None:
                context["failed_task_id"] = failed_task.task_id
                context["failed_task_error"] = failed_task.error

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
                if rule.channel == "email":
                    _spawn(_dispatch_email(rule, event, context))
                    continue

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
    """每小时（minute=10）巡检：每个活跃 trigger，回看 65 分钟窗口
    （起点不早于该 trigger 首次 run 时间），窗口内预期有触发却没有任何
    run 记录（含 SKIPPED）→ emit missed 事件。

    判定用「零记录」而非次数对比，原因：
    - 新注册 pipeline 的窗口会覆盖其注册前的时间段（次数对比必误报）；
    - 调度器 coalesce=True 会把密集触发合并为一次执行（次数对比必误报）；
    - 暂停/禁用期间的触发会留 SKIPPED 记录，视为已处理不算漏跑。
    「窗口内零记录」只抓真正的漏跑（服务宕机、进程被杀等）。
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

                first_run = repository.first_run_time(pipeline.id, trigger.id)
                if first_run is None:
                    # 该 trigger 从未有 run 记录（新注册/从未触发）：没有历史
                    # 基线可比对，跳过本次巡检，避免新任务首个巡检周期误报
                    continue
                # 窗口起点不早于首次 run 时间：pipeline 注册前的时间段不计入
                effective_start_naive = max(window_start_naive, first_run)
                effective_start_aware = effective_start_naive.astimezone()

                expected = _count_expected_fires(
                    trigger.schedule, effective_start_aware, now_aware
                )
                actual = repository.count_runs_in_window(
                    pipeline.id, trigger.id, effective_start_naive, now_naive
                )

                # 判定条件用「零记录」而非次数对比：coalesce 会把密集触发合并
                # 为一次执行；暂停/禁用期间的触发也留有 SKIPPED 记录。只有预期
                # 有触发却一条记录都没有，才是真正的漏跑（服务宕机等）。
                if expected >= 1 and actual == 0:
                    effective_minutes = max(
                        1,
                        round((now_naive - effective_start_naive).total_seconds() / 60),
                    )
                    _logger.warning(
                        "Missed runs: pipeline=%s trigger=%s expected=%d actual=%d "
                        "in window (%s, %s]",
                        pipeline.id,
                        trigger.id,
                        expected,
                        actual,
                        effective_start_naive,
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
                            "window_start": effective_start_naive.strftime(
                                "%Y-%m-%d %H:%M:%S"
                            ),
                            "window_end": now_naive.strftime("%Y-%m-%d %H:%M:%S"),
                            "status": "missed",
                            "detail": (
                                f"过去 {effective_minutes} 分钟窗口内"
                                f"预期运行 {expected} 次，实际 {actual} 次"
                            ),
                        },
                    )
            except Exception:
                _logger.warning("Missed patrol failed for %s", job_id, exc_info=True)
    except Exception:
        _logger.error("Missed patrol job failed", exc_info=True)


notification_manager = RuleManager()
