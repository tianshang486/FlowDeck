"""通知 payload 模板：json / wecom_text / wecom_markdown 三种格式 + 邮件 HTML。"""

from datetime import datetime
from html import escape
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


def _mention_text(rule: NotificationRuleSchema) -> list:
    """@ 名单（userid 列表），去空并保序去重。"""
    seen: list = []
    for user in rule.mentioned_list or []:
        if user and user not in seen:
            seen.append(user)
    return seen


def _run_link(context: dict) -> tuple:
    """运行详情链接：(url, 基地址是否已配置)。

    ``run_url`` 由通知引擎按 DB 设置项 base_url 生成；未配置时是相对路径
    ``/runs/{id}``，模板必须显式提示而不是伪装成可点击的绝对地址。
    """
    url = context.get("run_url")
    if not url:
        return "", False
    return str(url), bool(context.get("base_url"))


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
    failed_task_id = context.get("failed_task_id")
    run_url, base_configured = _run_link(context)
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
        if failed_task_id:
            lines.append(f"失败任务：{failed_task_id}")
        if error_summary:
            lines.append(f"错误：{error_summary}")
        if detail:
            lines.append(f"详情：{detail}")
        if run_url:
            if base_configured:
                lines.append(f"详情链接：{run_url}")
            else:
                lines.append(f"详情链接：{run_url}（相对路径，未配置站点地址）")
        text: Dict[str, Any] = {"content": "\n".join(lines)}
        # 企微 text 模板的 @ 走 mentioned_list（特殊值 "@all" 表示全员）
        mentioned = _mention_text(rule)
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
            f"> 耗时：{duration if duration is not None else '无'}"
        )
        if failed_task_id:
            content += f"\n> 失败任务：{failed_task_id}"
        content += f"\n> 错误：{error_summary if error_summary else '无'}"
        if detail:
            content += f"\n> 详情：{detail}"
        if run_url:
            # 企微 markdown 链接语法 [文本](url)；未配置基地址时只给路径并提示
            if base_configured:
                content += f"\n> 详情：[查看运行详情]({run_url})"
            else:
                content += f"\n> 详情：{run_url}（相对路径，未配置站点地址）"
        # 企微 markdown 模板的 @ 走 <@userid> 内联语法
        mentions = "".join(f"<@{user}>" for user in _mention_text(rule))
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
        "failed_task_id": failed_task_id,
        "run_url": run_url or None,
        "detail": detail,
    }


def render_email(
    rule: NotificationRuleSchema, event: str, context: dict
) -> tuple:
    """渲染邮件渠道的 (subject, html_body)。

    邮件正文使用 HTML，配置了站点基地址时运行详情链接可直接点击；
    未配置时明确提示「未配置站点地址」，只展示相对路径（避免发错误链接）。
    """
    pipeline_id = context.get("pipeline_id")
    run_id = context.get("run_id")
    status = context.get("status")
    start_time = _fmt_time(context.get("start_time"))
    duration = context.get("duration_seconds")
    error_summary = _error_summary(context.get("error"), limit=1500)
    failed_task_id = context.get("failed_task_id")
    detail = context.get("detail")
    run_url, base_configured = _run_link(context)
    event_cn = EVENT_DESCRIPTIONS.get(event, event)

    subject = f"[FlowDeck] {event_cn}：{pipeline_id or '-'}"
    if run_id is not None:
        subject += f" #{run_id}"

    rows = [("事件", event_cn)]
    if pipeline_id is not None:
        rows.append(("Pipeline", str(pipeline_id)))
    if run_id is not None:
        rows.append(("Run", str(run_id)))
    if status is not None:
        rows.append(("状态", str(status)))
    if start_time is not None:
        rows.append(("开始时间", str(start_time)))
    if duration is not None:
        rows.append(("耗时", f"{duration} 秒"))
    if failed_task_id:
        rows.append(("失败任务", str(failed_task_id)))
    if error_summary:
        rows.append(("错误", str(error_summary)))
    if detail:
        rows.append(("详情", str(detail)))

    body_rows = "".join(
        f'<tr><th align="left" style="padding:4px 12px 4px 0;color:#555;">'
        f"{escape(label)}</th><td style=\"padding:4px 0;\">{escape(value)}</td></tr>"
        for label, value in rows
    )

    if run_url and base_configured:
        link_html = (
            f'<a href="{escape(run_url, quote=True)}">{escape(run_url)}</a>'
        )
    elif run_url:
        link_html = (
            f"{escape(run_url)}"
            "（相对路径，未配置站点地址，无法生成可点击链接）"
        )
    else:
        link_html = ""

    link_row = (
        f'<tr><th align="left" style="padding:4px 12px 4px 0;color:#555;">'
        f"详情链接</th><td style=\"padding:4px 0;\">{link_html}</td></tr>"
        if link_html
        else ""
    )

    html_body = (
        '<div style="font-family:-apple-system,Segoe UI,Helvetica,Arial,sans-serif;'
        'font-size:14px;color:#222;">'
        '<h3 style="margin:0 0 12px;">FlowDeck 任务通知</h3>'
        f'<table style="border-collapse:collapse;">{body_rows}{link_row}</table>'
        "</div>"
    )

    return subject, html_body
