"""任务结果直发通知（企业微信机器人）。

任务执行成功后，按任务自身的通知配置把执行结果渲染成企微消息直接投递，
免去「只想把查询结果发出来」还要另建通知规则、单独写发消息逻辑的麻烦。

- 消息格式：auto = SQL / 存储过程走 markdown，Python 结构化结果（list /
  dict / set / tuple）走 markdown，其余走 text；也可强制 markdown / text；
- 空结果策略：ignore = 不发送；warn = 发送「执行结果为空」告警；
- 正文可在界面编辑（``${占位符}``），模板未包含 ``${result}`` 时自动追加结果块；
- 投递 fire-and-forget，任何失败只记 warning，绝不影响任务本身。
"""

import logging
import re
from datetime import datetime
from types import SimpleNamespace
from typing import Any, Dict, List, Optional, Tuple

_logger = logging.getLogger(__name__)

# 企微机器人正文上限：markdown 4096 字节、text 2048 字节，留一点余量
MAX_MARKDOWN_BYTES = 4000
MAX_TEXT_BYTES = 1900
# 单个单元格 / 标量的展示长度，避免一行把消息撑爆
MAX_CELL_CHARS = 80

STRUCTURED_TYPES = (list, tuple, dict, set, frozenset)

_TASK_TYPE_LABELS = {
    "sql": "SQL 脚本",
    "procedure": "存储过程",
    "python": "Python 脚本",
    "http": "HTTP 请求",
}

# 内置标准版式：用户留空 notify_template 时使用
DEFAULT_TEMPLATES = {
    "markdown": (
        "**任务执行结果**\n"
        "> 任务：${task_name}（${task_id}）\n"
        "> 类型：${task_type}\n"
        "> 状态：${status}\n"
        "> 时间：${time}\n"
        "> 耗时：${duration}\n\n"
        "${result}"
    ),
    "text": (
        "【任务执行结果】${task_name}（${task_id}）\n"
        "类型：${task_type}\n"
        "状态：${status}\n"
        "时间：${time}\n"
        "耗时：${duration}\n\n"
        "${result}"
    ),
}

_PLACEHOLDER_RE = re.compile(r"\$\{(\w+)\}")

# 测试消息用的样例结果
_SAMPLE_RESULTS: Dict[str, Any] = {
    "sql": {
        "rowcount": 2,
        "result_sets": [
            {
                "columns": ["id", "name", "amount"],
                "rows": [[1, "张三", 128.5], [2, "李四", 96.0]],
            }
        ],
    },
    "procedure": {
        "rowcount": 0,
        "result": 0,
        "procedure_output": [
            {
                "columns": ["项目", "值"],
                "rows": [["执行状态", "成功"], ["写入行数", "128"]],
            }
        ],
    },
    "python": {
        "result": [{"id": 1, "name": "张三"}, {"id": 2, "name": "李四"}],
        "logs": [],
    },
}


def _flatten(value: Any, limit: int = MAX_CELL_CHARS) -> str:
    """把任意值压成单行短文本（None 显示 NULL，超长截断）。"""
    text = "NULL" if value is None else str(value)
    text = " ".join(text.split())
    if len(text) > limit:
        text = text[: limit - 1] + "…"
    return text


def _truncate_bytes(text: str, limit: int) -> str:
    if len(text.encode("utf-8")) <= limit:
        return text
    suffix = "\n…（内容过长已截断）"
    budget = max(limit - len(suffix.encode("utf-8")), 0)
    return text.encode("utf-8")[:budget].decode("utf-8", "ignore") + suffix


def _python_payload(result: Any) -> Tuple[Any, List[Any]]:
    """Python 任务结果是 ``{"result": ..., "logs": [...]}``，取出真正的脚本结果。"""
    if isinstance(result, dict) and "result" in result and "logs" in result:
        return result.get("result"), result.get("logs") or []
    return result, []


def _sql_result_sets(result: Dict[str, Any]) -> List[Dict[str, Any]]:
    """存储过程输出结果集优先，其次普通 SQL 的结果集。"""
    return list(result.get("procedure_output") or result.get("result_sets") or [])


def is_empty_result(task_type: str, result: Any) -> bool:
    """判断本次执行结果是否为空。

    - SQL：有结果集时，所有结果集都没有行才算空；无结果集（DML）时
      rowcount 为 0 算空；
    - 存储过程：有输出结果集按结果集判断，否则返回值为 None/0 算空；
    - Python：未返回（None）或返回空容器 / 空字符串算空。
    """
    task_type = (task_type or "").lower()
    if task_type in ("sql", "procedure"):
        if not isinstance(result, dict):
            return result is None
        sets = _sql_result_sets(result)
        if sets:
            return all(not (item.get("rows") or []) for item in sets)
        if task_type == "procedure":
            return result.get("result") in (None, 0, "")
        return not result.get("rowcount")
    payload, _ = _python_payload(result)
    if payload is None:
        return True
    if isinstance(payload, (str, bytes, list, tuple, dict, set, frozenset)):
        return len(payload) == 0
    return False


def resolve_format(task_type: str, result: Any, preferred: str = "auto") -> str:
    """决定消息格式：显式 markdown/text 优先，auto 按任务类型与结果结构推断。"""
    preferred = (preferred or "auto").lower()
    if preferred in ("markdown", "text"):
        return preferred
    if (task_type or "").lower() in ("sql", "procedure"):
        return "markdown"
    payload, _ = _python_payload(result)
    return "markdown" if isinstance(payload, STRUCTURED_TYPES) else "text"


def _block(markdown: bool, title: str, lines: List[str]) -> str:
    if markdown:
        body = "\n".join(f"> {line}" for line in lines)
        return f"**{title}**\n{body}"
    return "\n".join([title, *lines])


def _format_row(columns: List[str], row: Any) -> str:
    if isinstance(row, (list, tuple)):
        if columns:
            pairs = []
            for index, value in enumerate(row):
                name = columns[index] if index < len(columns) else f"col{index + 1}"
                pairs.append(f"{name}={_flatten(value)}")
            return "，".join(pairs)
        return "，".join(_flatten(value) for value in row)
    return _flatten(row)


def _render_sql(markdown: bool, result: Dict[str, Any]) -> str:
    sets = _sql_result_sets(result)
    if not sets:
        lines = [f"影响行数：{result.get('rowcount') or 0}"]
        if result.get("result") is not None:
            lines.append(f"返回值：{_flatten(result.get('result'))}")
        return _block(markdown, "执行完成", lines)

    blocks = []
    for index, item in enumerate(sets, 1):
        rows = item.get("rows") or []
        columns = item.get("columns") or []
        title = "查询结果" if len(sets) == 1 else f"结果集 {index}"
        lines = [
            f"{no}. {_format_row(columns, row)}" for no, row in enumerate(rows, 1)
        ] or ["（无数据）"]
        blocks.append(_block(markdown, f"{title}（{len(rows)} 行）", lines))
    return "\n".join(blocks)


def _render_python(markdown: bool, value: Any) -> str:
    if isinstance(value, dict):
        lines = [
            f"{_flatten(key)}：{_flatten(item, 200)}" for key, item in value.items()
        ]
        return _block(markdown, f"脚本结果（{len(value)} 个字段）", lines or ["（无数据）"])
    if isinstance(value, (list, tuple)):
        lines = []
        for index, item in enumerate(value, 1):
            if isinstance(item, dict):
                pairs = "，".join(
                    f"{_flatten(key)}={_flatten(val)}" for key, val in item.items()
                )
                lines.append(f"{index}. {pairs}")
            else:
                lines.append(f"{index}. {_flatten(item, 200)}")
        return _block(markdown, f"脚本结果（{len(value)} 项）", lines or ["（无数据）"])
    if isinstance(value, (set, frozenset)):
        items = sorted(value, key=str)
        lines = [f"{no}. {_flatten(item, 200)}" for no, item in enumerate(items, 1)]
        return _block(markdown, f"脚本结果（{len(value)} 项）", lines or ["（无数据）"])
    return _block(markdown, "脚本结果", [_flatten(value, 500)])


def _render_result(task_type: str, result: Any, markdown: bool) -> str:
    if (task_type or "").lower() in ("sql", "procedure"):
        data = result if isinstance(result, dict) else {"result": result}
        return _render_sql(markdown, data)
    payload, _ = _python_payload(result)
    return _render_python(markdown, payload)


def _empty_block(markdown: bool) -> str:
    if markdown:
        return "**⚠️ 执行结果为空**\n> 本次执行没有返回任何数据"
    return "⚠️ 执行结果为空：本次执行没有返回任何数据"


def _image_note(markdown: bool, total_rows: int) -> str:
    text = f"明细见上方图片（共 {total_rows} 行）"
    return f"> {text}" if markdown else text


def _image_enabled(row: Any) -> bool:
    """图片开关默认开启：历史行该列为 NULL 时按开启处理。"""
    value = getattr(row, "notify_image_enabled", True)
    return True if value is None else bool(value)


def _table_sets(task_type: str, result: Any) -> List[Dict[str, Any]]:
    """取有数据的表格结果集（图片只画内容，不带标题）。"""
    if task_type not in ("sql", "procedure") or not isinstance(result, dict):
        return []
    return [
        {"columns": item.get("columns") or [], "rows": item["rows"]}
        for item in _sql_result_sets(result)
        if item.get("rows")
    ]


def _template_values(
    row: Any, result: Any, started_at: Optional[datetime], run_id: Optional[str]
) -> Dict[str, Any]:
    now = datetime.now()
    start = started_at or now
    duration = max((now - start).total_seconds(), 0.0)
    payload, logs = _python_payload(result)

    rowcount: Any = ""
    if (getattr(row, "task_type", "") or "").lower() in ("sql", "procedure"):
        if isinstance(result, dict):
            sets = _sql_result_sets(result)
            # 有结果集时行数取实际返回行数（SELECT 的 rowcount 恒为 0）
            rowcount = (
                sum(len(item.get("rows") or []) for item in sets)
                if sets
                else result.get("rowcount") or 0
            )
    elif isinstance(payload, (list, tuple, dict, set, frozenset)):
        rowcount = len(payload)
    elif payload is not None:
        rowcount = 1

    return {
        "task_id": getattr(row, "id", ""),
        "task_name": getattr(row, "name", ""),
        "task_type": _TASK_TYPE_LABELS.get(
            (getattr(row, "task_type", "") or "").lower(), getattr(row, "task_type", "")
        ),
        "status": "成功",
        "time": start.strftime("%Y-%m-%d %H:%M:%S"),
        "duration": f"{duration:.1f}s",
        "rowcount": rowcount,
        "run_id": run_id or "",
        "logs": "\n".join(str(line) for line in logs[-20:]),
    }


def render_message(template: str, values: Dict[str, Any], result_block: str) -> str:
    """替换 ``${xxx}`` 占位符；模板没有 ``${result}`` 时把结果块追加到末尾。"""
    has_result_slot = "${result}" in template
    content = _PLACEHOLDER_RE.sub(
        lambda match: (
            result_block
            if match.group(1) == "result"
            else str(values.get(match.group(1), match.group(0)))
        ),
        template,
    ).strip()
    if not has_result_slot:
        content = f"{content}\n\n{result_block}" if content else result_block
    return content


def build_payload(
    row: Any,
    result: Any,
    started_at: Optional[datetime] = None,
    run_id: Optional[str] = None,
    include_detail: bool = True,
) -> Optional[Dict[str, Any]]:
    """按任务配置生成文字消息体；空结果且策略为 ignore 时返回 None。

    ``include_detail=False``：明细由图片承载，正文只留标题与「明细见图片」。
    """
    task_type = (getattr(row, "task_type", "") or "sql").lower()
    empty = is_empty_result(task_type, result)
    policy = (getattr(row, "notify_empty_policy", None) or "ignore").lower()
    if empty and policy != "warn":
        return None

    fmt = resolve_format(task_type, result, getattr(row, "notify_format", None) or "auto")
    markdown = fmt == "markdown"
    if empty:
        block = _empty_block(markdown)
    elif include_detail:
        block = _render_result(task_type, result, markdown)
    else:
        total_rows = sum(len(item.get("rows") or []) for item in _table_sets(task_type, result))
        block = _image_note(markdown, total_rows)

    template = (getattr(row, "notify_template", None) or "").strip()
    if not template:
        template = DEFAULT_TEMPLATES[fmt]
    content = render_message(
        template, _template_values(row, result, started_at, run_id), block
    )
    content = _truncate_bytes(
        content, MAX_MARKDOWN_BYTES if markdown else MAX_TEXT_BYTES
    )

    if markdown:
        return {"msgtype": "markdown", "markdown": {"content": content}}
    return {"msgtype": "text", "text": {"content": content}}


def build_payloads(
    row: Any,
    result: Any,
    started_at: Optional[datetime] = None,
    run_id: Optional[str] = None,
) -> List[Dict[str, Any]]:
    """本次结果要发的所有消息：表格类结果先生成图片，正文说明明细见图片。

    图片渲染失败（无 Pillow / 无中文字体 / 超过 2MB）时自动退回纯文字，
    保证通知本身不会因为图片能力缺失而丢失。
    """
    task_type = (getattr(row, "task_type", "") or "sql").lower()
    empty = is_empty_result(task_type, result)
    if empty:
        payload = build_payload(row, result, started_at, run_id)
        return [payload] if payload else []

    text_payload = build_payload(row, result, started_at, run_id, include_detail=False)
    sets = _table_sets(task_type, result)
    if _image_enabled(row) and sets:
        try:
            from flowdeck.notifications.table_image import (
                build_image_payload,
                render_table_image,
            )

            image_bytes = render_table_image(sets)
            if image_bytes:
                return [build_image_payload(image_bytes), text_payload]
        except Exception:
            _logger.warning("结果表格转图片失败，改发文字明细", exc_info=True)

    # 图片不可用：正文补回完整明细
    payload = build_payload(row, result, started_at, run_id)
    return [payload] if payload else []


def notify_task_result(
    pipeline_id: str,
    task_id: str,
    result: Any,
    started_at: Optional[datetime] = None,
    run_id: Optional[str] = None,
) -> None:
    """任务成功后按任务配置直发企微；任何异常只记 warning，不影响任务。"""
    try:
        from flowdeck.database import repository

        row = repository.get_ui_pipeline(pipeline_id)
        if row is None or not bool(getattr(row, "notify_enabled", False)):
            return

        webhook = (getattr(row, "notify_webhook", "") or "").strip()
        if not webhook:
            _logger.warning(
                "任务 %s 已启用结果通知但未配置 webhook，已跳过发送", task_id
            )
            return

        payloads = build_payloads(row, result, started_at, run_id)
        if not payloads:
            return

        from flowdeck.notifications.engine import send_webhooks

        send_webhooks(webhook, payloads)
    except Exception:
        _logger.warning("任务结果通知失败（task=%s）", task_id, exc_info=True)


def build_test_payloads(
    *,
    task_type: str,
    task_name: str = "",
    task_id: str = "",
    notify_format: str = "auto",
    template: Optional[str] = None,
    empty_policy: str = "ignore",
    image_enabled: bool = True,
) -> List[Dict[str, Any]]:
    """用样例结果渲染测试消息（不落库），与正式执行共用同一套渲染逻辑。"""
    task_type = (task_type or "sql").lower()
    row = SimpleNamespace(
        id=task_id or "demo_task",
        name=task_name or "测试任务",
        task_type=task_type,
        notify_format=notify_format or "auto",
        notify_template=template,
        notify_empty_policy=empty_policy or "ignore",
        notify_image_enabled=image_enabled,
    )
    payloads = build_payloads(
        row, _SAMPLE_RESULTS.get(task_type, _SAMPLE_RESULTS["sql"]), datetime.now()
    )
    if not payloads:
        payloads = [
            {
                "msgtype": "text",
                "text": {
                    "content": "测试消息：样例结果为空且策略为忽略，正式执行时不会发送。"
                },
            }
        ]
    return payloads


async def send_test(webhook: str, payload: Dict[str, Any]) -> Dict[str, Any]:
    """同步等待一次投递，供界面「发送测试消息」使用；返回 ok/error。"""
    import httpx

    try:
        async with httpx.AsyncClient() as client:
            response = await client.post(webhook, json=payload, timeout=10)
    except Exception as exc:  # noqa: BLE001 - 需要把错误原样回给界面
        return {"ok": False, "error": str(exc)}

    if response.status_code >= 300:
        return {
            "ok": False,
            "error": f"HTTP {response.status_code}: {response.text[:200]}",
        }

    try:
        data = response.json()
    except ValueError:
        return {"ok": True, "error": None}

    errcode = data.get("errcode")
    if errcode not in (None, 0):
        return {"ok": False, "error": f"errcode={errcode} {data.get('errmsg', '')}"}
    return {"ok": True, "error": None}
