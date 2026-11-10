"""ui_task_tools 路由：HTTP / Python 任务的编辑辅助（凭证列表、渲染预览、试跑）。

与 ``ui_pipelines`` 同一资源前缀，但职责不同：这里只做「不落库的编辑期动作」，
不改任务定义。三条约定与既有能力保持一致：

- 试跑失败也返回 200 + ``ok: false`` + 中文错误详情（同 ``/datasources/{name}/test``），
  区别于「配置本身非法」的 422；
- 测试与正式执行走同一套构造/发送/校验函数（ADR-9：测得过 = 跑起来一样）；
- 凭证只下发摘要，密文永不出现在任何响应体里（同「凭证不落库」铁律）。
"""

import json
import logging
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, ValidationError

from flowdeck.notifications import table_image
from flowdeck.notifications.task_result import build_test_payloads, send_test
from flowdeck.tasks.http_executor import (
    HttpRequestSpec,
    credential_summaries,
    get_credential,
    render_http_request,
    test_http_request,
    validate_request_spec,
    validation_error_summary,
)
from flowdeck.tasks.paramdefs import (
    ParamDef,
    param_defaults,
    param_names,
    parse_param_defs,
)
from flowdeck.tasks.paramextract import extract_task_params
from flowdeck.tasks.python_executor import check_script, test_python_script
from flowdeck.tasks.timevars import build_time_vars, render_vars

router = APIRouter(prefix="/ui-pipelines", tags=["UI Task Tools"])

_logger = logging.getLogger(__name__)


def _fail(detail: str) -> None:
    raise HTTPException(status_code=422, detail=detail)


def _resolve_defs(raw: Optional[List[Dict[str, Any]]]) -> List[ParamDef]:
    if not raw:
        return []
    try:
        return parse_param_defs(json.dumps(raw, ensure_ascii=False))
    except ValueError as exc:
        _fail(str(exc))


def _resolve_values(
    defs: List[ParamDef], overrides: Optional[Dict[str, str]]
) -> Dict[str, str]:
    """编辑期取值：默认值 + 手工覆盖（不做必填校验，渲染时缺值会明确报错）。"""
    try:
        return build_time_vars(
            overrides, declared=param_defaults(defs), declared_names=param_names(defs)
        )
    except ValueError as exc:
        _fail(str(exc))


def _resolve_http_spec(raw: Optional[Dict[str, Any]]) -> HttpRequestSpec:
    if not raw:
        _fail("缺少请求配置（request）")
    try:
        return HttpRequestSpec.model_validate(raw)
    except ValidationError as exc:
        _fail(f"请求配置无效（{validation_error_summary(exc)}）")


def _check_credential(spec: HttpRequestSpec, credential: Optional[str]) -> Optional[str]:
    name = (credential or "").strip() or None
    if spec.auth.type == "credential":
        if not name:
            _fail("认证方式为「使用凭证」时必须选择凭证")
        try:
            get_credential(name)
        except ValueError as exc:
            _fail(str(exc))
    elif name:
        _fail("认证方式为「无认证」时请清空凭证（credential 请留空）")
    try:
        validate_request_spec(spec, name)
    except ValueError as exc:
        _fail(str(exc))
    return name


# ---------------------------------------------------------------------------
# 按用声明：从任务主体提取参数建议（AST / 正则，解析不执行）
# ---------------------------------------------------------------------------


class ExtractInput(BaseModel):
    task_type: str
    sql_text: str = ""
    """python 类型的脚本源码；sql / procedure 类型为主体文本"""
    request: Optional[Dict[str, Any]] = None
    """http 类型的请求规格（取 url / query / headers / body 里的 ${var}）"""
    extra_texts: Optional[List[str]] = None
    """补充参与 ${var} 提取的文本（如存储过程参数值）"""


@router.post("/params/extract")
def extract_params(body: ExtractInput):
    """参数建议：python 用 AST 识别 params['x'] / params.get('x', 字面量)，
    ${var} 世界用正则（内置时间变量除外）。只解析不执行；语法错返回
    ``syntax_ok: false`` 而非 422（前端提示先修语法）。"""
    try:
        return extract_task_params(body.task_type, body.sql_text, body.request, body.extra_texts)
    except ValueError as exc:
        _fail(str(exc))


# ---------------------------------------------------------------------------
# 凭证列表（只有摘要，绝不含密文）
# ---------------------------------------------------------------------------


@router.get("/credentials")
def list_credentials():
    """API 凭证列表：名称 + 类型 + 非密文摘要（username / header 名 / token_url）。"""
    return {"credentials": credential_summaries()}


# ---------------------------------------------------------------------------
# 渲染预览（只渲染不执行）
# ---------------------------------------------------------------------------


class RenderInput(BaseModel):
    task_type: str
    sql_text: str = ""
    """python 类型的脚本源码"""
    request: Optional[Dict[str, Any]] = None
    """http 类型的请求规格"""
    credential: Optional[str] = None
    param_defs: Optional[List[Dict[str, Any]]] = None
    var_overrides: Optional[Dict[str, str]] = None
    """变量覆盖预览（如 {"data_date": "2026-10-01"} 模拟补数渲染结果）"""


@router.post("/render")
def render_task(body: RenderInput):
    """渲染预览：http 出**脱敏**后的请求（方法/URL/头/查询/体），
    python 出渲染后脚本 + ``syntax_ok``（不执行、不发送）。
    """
    defs = _resolve_defs(body.param_defs)
    values = _resolve_values(defs, body.var_overrides)
    names = param_names(defs)

    if body.task_type == "http":
        spec = _resolve_http_spec(body.request)
        credential = _check_credential(spec, body.credential)
        try:
            request = render_http_request(spec, values, names, credential, redact=True)
        except ValueError as exc:
            _fail(str(exc))
        return {"task_type": "http", "request": request.model_dump()}

    if body.task_type == "python":
        try:
            script = render_vars(body.sql_text, values, names)
        except ValueError as exc:
            _fail(str(exc))
        syntax_ok = True
        error: Optional[str] = None
        try:
            check_script(script)
        except ValueError as exc:
            syntax_ok = False
            error = str(exc)
        return {
            "task_type": "python",
            "script": script,
            "syntax_ok": syntax_ok,
            "error": error,
        }

    _fail("渲染预览仅支持 http / python 类型（SQL 与存储过程请用 /preview）")


# ---------------------------------------------------------------------------
# 试跑（真实发一次请求 / 真跑一次脚本；失败也 200 + ok:false）
# ---------------------------------------------------------------------------


class HttpTestInput(BaseModel):
    request: Dict[str, Any]
    credential: Optional[str] = None
    param_defs: Optional[List[Dict[str, Any]]] = None
    var_overrides: Optional[Dict[str, str]] = None


@router.post("/http/test")
def test_http_task(body: HttpTestInput):
    """测试请求：真实发一次（含凭证解析），返回状态码/耗时/响应头/响应体。"""
    spec = _resolve_http_spec(body.request)
    credential = _check_credential(spec, body.credential)
    defs = _resolve_defs(body.param_defs)
    values = _resolve_values(defs, body.var_overrides)
    return test_http_request(spec, credential, values, param_names(defs))


class PythonTestInput(BaseModel):
    script: str
    param_defs: Optional[List[Dict[str, Any]]] = None
    var_overrides: Optional[Dict[str, str]] = None


@router.post("/python/test")
def test_python_task(body: PythonTestInput):
    """测试脚本：真跑一次（线程池 + 超时早退），返回 result 与回显日志。"""
    defs = _resolve_defs(body.param_defs)
    values = _resolve_values(defs, body.var_overrides)
    return test_python_script(
        body.script, values, "ui-task-preview", param_names(defs)
    )


class NotifyTestInput(BaseModel):
    task_type: str = "sql"
    task_name: Optional[str] = None
    task_id: Optional[str] = None
    webhook: str
    format: str = "auto"
    template: Optional[str] = None
    empty_policy: str = "ignore"
    image_enabled: bool = True


@router.post("/notify/test")
async def test_notify_task(body: NotifyTestInput):
    """按当前表单配置发送样例结果到企微机器人（联调 webhook 与正文版式）。

    与正式执行共用同一套渲染函数（ADR-9：测得过 = 跑起来一样）；
    发送失败返回 200 + ``ok: false`` + 原因，配置本身非法才是 422。
    """
    webhook = (body.webhook or "").strip()
    if not webhook.startswith(("http://", "https://")):
        _fail("请填写有效的企业微信机器人 webhook")
    if body.format not in ("auto", "markdown", "text"):
        _fail("通知格式必须是 auto / markdown / text 之一")
    if body.empty_policy not in ("ignore", "warn"):
        _fail("空结果策略必须是 ignore / warn 之一")

    payloads = build_test_payloads(
        task_type=body.task_type,
        task_name=body.task_name or "",
        task_id=body.task_id or "",
        notify_format=body.format,
        template=body.template,
        empty_policy=body.empty_policy,
        image_enabled=body.image_enabled,
    )

    errors = []
    for payload in payloads:
        outcome = await send_test(webhook, payload)
        if not outcome["ok"]:
            errors.append(outcome["error"])
    return {
        "ok": not errors,
        "error": "；".join(str(e) for e in errors) if errors else None,
        "payloads": payloads,
        "image_supported": table_image.is_available(),
    }
