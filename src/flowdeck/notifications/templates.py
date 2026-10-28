"""通知 payload 模板：json / wecom_text / wecom_markdown 三种格式。"""

from datetime import datetime
from typing import Any, Dict

from flowdeck.notifications.rules import NotificationRuleSchema

EVENT_DESCRIPTIONS = {
    "succeeded": "任务成功",
    "failed": "任务失败",
    "timeout": "任务超时",
    "missed": "任务漏跑",
    "skipped": "任务跳过",
    "alert": "业务告警",
}

_TIME_FORMAT = "%Y-%m-%d %H:%M:%S"


def _fmt_time(value: Any) -> Any:
    """datetime → ``%Y-%m-%d %H:%M:%S``，其余原样返回。"""
    if isinstance(value, datetime):
        return value.strftime(_TIME_FORMAT)
    return value


def _truncate(value: Any, limit: int = 200) -> Any:
    if not isinstance(value, str) or len(value) <= limit:
        return value
    return value[:limit] + "…"


def _error_summary(error: Any, limit: int = 200) -> Any:
    """给人看的错误摘要：traceback 取最后一行（异常类型与消息，信息量最大，
    截头部只会剩文件路径）；单行或超长时退化为普通截断。"""
    if not isinstance(error, str) or not error:
        return error
    lines = [line for line in error.strip().splitlines() if line.strip()]
    if len(lines) >= 2 and len(lines[-1]) <= limit:
        return lines[-1]
    return _truncate(error, limit)


def _mentioned_list(rule: NotificationRuleSchema) -> list:
    """@ 名单（userid 列表），去空并保序去重。"""
    seen: list = []
    for user in rule.mentioned_list or []:
        if user and user not in seen:
            seen.append(user)
    return seen


def render_payload(
    rule: NotificationRuleSchema, event: str, context: dict
) -> Dict[str, Any]:
    """按 rule.template 渲染 webhook payload（JSON 可直接 POST）。"""
    pipeline_id = context.get("pipeline_id")
    run_id = context.get("run_id")
    status = context.get("status")
    start_time = _fmt_time(context.get("start_time"))
    duration = context.get("duration_seconds")
    error = _truncate(context.get("error"))
    error_summary = _error_summary(context.get("error"))
    detail = context.get("detail")
    event_cn = EVENT_DESCRIPTIONS.get(event, event)

    if rule.template == "wecom_text":
        lines = [f"[FlowDeck] {event_cn}：{pipeline_id}"]
        if run_id is not None:
            lines.append(f"Run：{run_id}")
        lines.append(f"状态：{status if status is not None else event}")
        if start_time is not None:
            lines.append(f"开始时间：{start_time}")
        if duration is not None:
            lines.append(f"耗时：{duration}秒")
        if error_summary:
            lines.append(f"错误：{error_summary}")
        if detail:
            lines.append(f"详情：{detail}")
        text: Dict[str, Any] = {"content": "\n".join(lines)}
        # 企微 text 模板的 @ 走 mentioned_list（特殊值 "@all" 表示全员）
        mentioned = _mentioned_list(rule)
        if mentioned:
            text["mentioned_list"] = mentioned
        return {"msgtype": "text", "text": text}

    if rule.template == "wecom_markdown":
        content = (
            "**任务通知**\n"
            f"> 事件：{event_cn}\n"
            f"> Pipeline：{pipeline_id}\n"
            f"> Run：{run_id if run_id is not None else '无'}\n"
            f"> 状态：{status if status is not None else event}\n"
            f"> 耗时：{duration if duration is not None else '无'}\n"
            f"> 错误：{error_summary if error_summary else '无'}"
        )
        if detail:
            content += f"\n> 详情：{detail}"
        # 企微 markdown 模板的 @ 走 <@userid> 内联语法
        mentions = "".join(f"<@{user}>" for user in _mentioned_list(rule))
        if mentions:
            content += f"\n{mentions}"
        return {"msgtype": "markdown", "markdown": {"content": content}}

    # 默认 json
    return {
        "event": event,
        "pipeline_id": pipeline_id,
        "run_id": run_id,
        "status": status,
        "start_time": start_time,
        "duration_seconds": duration,
        "error": error,
        "detail": detail,
    }


def render_email(
    rule: NotificationRuleSchema, event: str, context: dict
) -> tuple:
    """渲染邮件渠道的 (subject, body)。

    简版实现：纯文本正文，不使用 rule.template（wecom 模板是企微
    webhook 专用格式）；内容取自与 webhook 相同的事件上下文。
    """
    pipeline_id = context.get("pipeline_id")
    run_id = context.get("run_id")
    status = context.get("status")
    start_time = _fmt_time(context.get("start_time"))
    duration = context.get("duration_seconds")
    error_summary = _error_summary(context.get("error"), limit=1500)
    detail = context.get("detail")
    event_cn = EVENT_DESCRIPTIONS.get(event, event)

    subject = f"[FlowDeck] {event_cn}：{pipeline_id or '-'}"
    if run_id is not None:
        subject += f" #{run_id}"

    lines = [f"事件：{event_cn}"]
    if pipeline_id is not None:
        lines.append(f"Pipeline：{pipeline_id}")
    if run_id is not None:
        lines.append(f"Run：{run_id}")
    if status is not None:
        lines.append(f"状态：{status}")
    if start_time is not None:
        lines.append(f"开始时间：{start_time}")
    if duration is not None:
        lines.append(f"耗时：{duration} 秒")
    if error_summary:
        lines.append(f"错误：{error_summary}")
    if detail:
        lines.append(f"详情：{detail}")

    return subject, "\n".join(lines)
