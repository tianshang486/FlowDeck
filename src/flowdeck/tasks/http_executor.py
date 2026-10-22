"""HTTP API 请求任务执行器（UI 任务使用）。

一条链路贯穿「界面预览 / 测试请求 / 定时执行」：解析请求规格（``request_json``）
→ 渲染 ``${变量}`` → 应用命名凭证 → 发送 → 成功判定 → 组装任务输出。
测试端点与任务执行复用同一套构造/发送/校验函数（沿用 ADR-9「测试与执行
同一条转译链」，测得过 = 跑起来就是同一个行为）。

凭证不落库：任务只存凭证**名称**，真实密钥在配置文件 ``api_credentials`` 段，
输出/日志/错误里统一脱敏（Authorization、``secret=true`` 的 header、
放在 query 里的 api_key 一律替换为 ``***``）。

依赖：核心依赖 httpx（零新增）。不支持的场景（文件上传、分页轮询、cookie
会话、OAuth2 授权码/refresh、代理）明确不做，见文档「HTTP 任务能力边界」。
"""

import json
import logging
import re
import threading
import time
from typing import Any, Dict, List, Literal, Optional, Sequence, Tuple

import httpx
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from flowdeck.config import (
    ApiCredentialSpec,
    ApiKeyCredential,
    BasicCredential,
    BearerCredential,
    OAuth2ClientCredentials,
    settings,
)
from flowdeck.tasks.timevars import render_vars

_logger = logging.getLogger(__name__)

REDACTED = "***"
"""脱敏占位符（输出、日志、错误里一律用它替换密钥）"""

DEFAULT_TIMEOUT_SECONDS = 30.0
TOKEN_CACHE_SAFETY_SECONDS = 60
"""OAuth2 token 提前 60 秒过期（避开边界时刻换到刚失效的 token）"""


# ---------------------------------------------------------------------------
# 请求规格（request_json 的 schema）
# ---------------------------------------------------------------------------


class KVItem(BaseModel):
    """键值对条目（query / headers / form / multipart 共用）。"""

    key: str = ""
    value: str = ""
    enabled: bool = True
    secret: bool = False
    """标记为密钥：输出与日志里的值一律脱敏"""

    model_config = ConfigDict(extra="forbid")


class AuthSpec(BaseModel):
    """认证方式：none（无认证）/ credential（使用任务字段指定的命名凭证）。"""

    type: Literal["none", "credential"] = "none"

    model_config = ConfigDict(extra="forbid")


class BodySpec(BaseModel):
    """请求体：按 mode 切换具体内容。"""

    mode: Literal["none", "json", "form", "multipart", "text"] = "none"
    json_text: str = Field(default="", alias="json")
    """json 模式：JSON 文本（支持 ${变量}，保存/预览时做语法校验）"""
    form: List[KVItem] = Field(default_factory=list)
    multipart: List[KVItem] = Field(default_factory=list)
    text: str = ""
    content_type: Optional[str] = None
    """text 模式的 Content-Type（缺省 text/plain）"""

    model_config = ConfigDict(extra="forbid", populate_by_name=True)
    """JSON 键名沿用 ``json``（前端契约），Python 侧用 ``json_text``
    避免遮蔽 ``BaseModel.json()``；存库与下发时按别名序列化"""


class OptionsSpec(BaseModel):
    """发送选项。"""

    timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS
    verify_tls: bool = True
    follow_redirects: bool = True
    max_redirects: int = 5

    model_config = ConfigDict(extra="forbid")


class JsonCheck(BaseModel):
    """一条 JSON 响应断言（路径为自写点路径，不引 jsonpath 依赖）。"""

    path: str = "$"
    op: Literal["exists", "equals", "not_equals", "contains", "regex", "gt", "lt"] = "equals"
    value: Optional[str] = None
    enabled: bool = True

    model_config = ConfigDict(extra="forbid")


class VerifySpec(BaseModel):
    """成功判定：状态码范围 + JSON 断言，任一不过即 run FAILED。"""

    status_codes: str = "200-299"
    json_checks: List[JsonCheck] = Field(default_factory=list)

    model_config = ConfigDict(extra="forbid")


class ResponseSpec(BaseModel):
    """响应留档策略。"""

    truncate_kb: int = 16
    capture_headers: List[str] = Field(default_factory=list)
    store_body: Literal["json", "text", "none"] = "json"

    model_config = ConfigDict(extra="forbid")


class HttpRequestSpec(BaseModel):
    """整个请求规格（``request_json`` 列的 schema）。"""

    version: int = 1
    method: Literal["GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"] = "GET"
    url: str = ""
    query: List[KVItem] = Field(default_factory=list)
    headers: List[KVItem] = Field(default_factory=list)
    auth: AuthSpec = Field(default_factory=AuthSpec)
    body: BodySpec = Field(default_factory=BodySpec)
    options: OptionsSpec = Field(default_factory=OptionsSpec)
    verify: VerifySpec = Field(default_factory=VerifySpec)
    response: ResponseSpec = Field(default_factory=ResponseSpec)

    model_config = ConfigDict(extra="forbid")


def validation_error_summary(exc: ValidationError) -> str:
    """把 pydantic 校验错误压成一行摘要（API 层 422 详情用）。

    ui_pipelines / ui_task_tools 路由与 parse_request_spec 共用，
    保证四类任务的「配置无效」报错格式一致。
    """
    first = exc.errors()[0] if exc.errors() else {}
    loc = ".".join(str(p) for p in first.get("loc", ()))
    msg = first.get("msg", "格式错误")
    return f"{loc}: {msg}" if loc else str(msg)


def parse_request_spec(raw: Optional[str]) -> Optional[HttpRequestSpec]:
    """解析 ``request_json`` 列 → HttpRequestSpec；非法时抛 ValueError（中文）。

    空值返回 None（非 http 任务无需请求规格）。
    """
    if not raw or not raw.strip():
        return None
    try:
        data = json.loads(raw)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"请求配置 JSON 无效: {exc}") from exc
    if not isinstance(data, dict):
        raise ValueError("请求配置必须是 JSON 对象")
    try:
        return HttpRequestSpec.model_validate(data)
    except ValidationError as exc:
        raise ValueError(f"请求配置无效（{validation_error_summary(exc)}）") from exc


def parse_status_codes(raw: str) -> List[Tuple[int, int]]:
    """``"200-299"`` / ``"200,201"`` → 区间列表；非法时抛 ValueError。"""
    ranges: List[Tuple[int, int]] = []
    for part in (raw or "").split(","):
        part = part.strip()
        if not part:
            continue
        try:
            if "-" in part:
                lo_text, _, hi_text = part.partition("-")
                lo, hi = int(lo_text.strip()), int(hi_text.strip())
            else:
                lo = hi = int(part)
        except ValueError as exc:
            raise ValueError(
                f"状态码范围 `{part}` 无效（示例：200-299 或 200,204）"
            ) from exc
        if not (100 <= lo <= hi <= 599):
            raise ValueError(f"状态码范围 `{part}` 超出 100-599")
        ranges.append((lo, hi))

    if not ranges:
        raise ValueError("状态码范围不能为空（示例：200-299）")
    return ranges


def validate_request_spec(spec: HttpRequestSpec, credential_name: Optional[str]) -> None:
    """保存与注册前的规格校验（不通过抛 ValueError，API 层转 422）。"""
    if not (spec.url or "").strip():
        raise ValueError("请求 URL 不能为空")
    url = spec.url.strip()
    if "://" not in url:
        raise ValueError("请求 URL 必须以 http:// 或 https:// 开头")
    scheme = url.split("://", 1)[0].lower()
    if scheme not in ("http", "https"):
        raise ValueError(f"请求 URL 的协议 `{scheme}` 不受支持（仅 http/https）")

    parse_status_codes(spec.verify.status_codes)

    if spec.body.mode == "json" and (spec.body.json_text or "").strip():
        try:
            json.loads(spec.body.json_text)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"请求体 JSON 无效: {exc}") from exc
        # 变量渲染后仍是合法 JSON 才能发送；把占位符换成 0 先试一次
        probe = re.sub(r"\$\{[A-Za-z_][A-Za-z0-9_]*\}", "0", spec.body.json_text)
        try:
            json.loads(probe)
        except (TypeError, ValueError):
            raise ValueError(
                "请求体 JSON 里的 ${变量} 必须整体处于字符串值中"
                "（如 \"{\\\"date\\\": \\\"${data_date}\\\"}\"）"
            ) from None

    for index, check in enumerate(spec.verify.json_checks, 1):
        if not (check.path or "").strip():
            raise ValueError(f"第 {index} 条响应断言缺少路径")
        if not (check.path or "").strip().startswith("$"):
            raise ValueError(
                f"第 {index} 条响应断言的路径应以 $ 开头（如 $.code）"
            )
        if check.enabled and check.op in ("equals", "not_equals", "contains", "regex", "gt", "lt"):
            if check.value is None:
                raise ValueError(f"第 {index} 条响应断言缺少比较值")

    if spec.auth.type == "credential" and not (credential_name or "").strip():
        raise ValueError("认证方式为「使用凭证」时必须选择凭证")
    if spec.options.timeout_seconds <= 0:
        raise ValueError("超时时间必须大于 0")
    if spec.response.truncate_kb < 0:
        raise ValueError("响应体保留上限不能为负数")


# ---------------------------------------------------------------------------
# 凭证解析与摘要（摘要绝不包含密文）
# ---------------------------------------------------------------------------


def get_credential(name: Optional[str]) -> Optional[ApiCredentialSpec]:
    """按名称取凭证定义；未定义时抛 ValueError（中文，指向配置文件）。"""
    if not (name or "").strip():
        return None
    cred = settings.api_credentials.get(name)
    if cred is None:
        raise ValueError(
            f"凭证 `{name}` 未在配置文件 api_credentials 段定义"
        )
    return cred


def describe_credential(name: str, cred: ApiCredentialSpec) -> Dict[str, Any]:
    """凭证摘要（名称 + 类型 + 非密文信息），用于前端下拉展示。"""
    info: Dict[str, Any] = {"name": name, "type": cred.type}
    if isinstance(cred, BasicCredential):
        info["summary"] = f"用户名 {cred.username}"
    elif isinstance(cred, BearerCredential):
        info["summary"] = "静态 Token"
    elif isinstance(cred, ApiKeyCredential):
        location = "请求头" if cred.in_ == "header" else "查询参数"
        info["summary"] = f"{location} {cred.key}"
    elif isinstance(cred, OAuth2ClientCredentials):
        info["summary"] = f"token_url {cred.token_url}"
        info["token_url"] = cred.token_url
    return info


def credential_summaries() -> List[Dict[str, Any]]:
    """全部凭证摘要（按名称排序），接口直接下发前端。"""
    return [
        describe_credential(name, cred)
        for name, cred in sorted(settings.api_credentials.items())
    ]


# ---------------------------------------------------------------------------
# OAuth2 token 缓存（进程级共享，带锁；同一凭证并发只换一次 token）
# ---------------------------------------------------------------------------

_token_cache: Dict[str, Tuple[str, float]] = {}
_token_lock = threading.Lock()


def _token_cache_key(cred: OAuth2ClientCredentials) -> str:
    return f"{cred.token_url}|{cred.client_id}|{cred.scope or ''}"


def _fetch_oauth_token(cred: OAuth2ClientCredentials) -> str:
    """换 token（命中缓存直接返回）；失败抛 ValueError（中文）。"""
    key = _token_cache_key(cred)
    with _token_lock:
        cached = _token_cache.get(key)
        if cached and cached[1] > time.time():
            return cached[0]

        try:
            response = httpx.post(
                cred.token_url,
                data={
                    "grant_type": "client_credentials",
                    **({"scope": cred.scope} if cred.scope else {}),
                },
                auth=httpx.BasicAuth(cred.client_id, cred.client_secret),
                timeout=DEFAULT_TIMEOUT_SECONDS,
            )
        except httpx.HTTPError as exc:
            raise ValueError(
                f"OAuth2 换 token 失败：{_translate_http_error(exc, DEFAULT_TIMEOUT_SECONDS)}"
            ) from exc

        if response.status_code >= 400:
            raise ValueError(
                f"OAuth2 换 token 失败：HTTP {response.status_code} "
                f"{_truncate_text(response.text, 500)}"
            )
        try:
            payload = response.json()
        except ValueError as exc:
            raise ValueError(
                "OAuth2 换 token 失败：token 接口返回的不是 JSON"
            ) from exc

        token = payload.get("access_token")
        if not token:
            raise ValueError("OAuth2 换 token 失败：响应里没有 access_token 字段")

        try:
            expires_in = float(payload.get("expires_in") or 300)
        except (TypeError, ValueError):
            expires_in = 300.0
        ttl = max(expires_in - TOKEN_CACHE_SAFETY_SECONDS, 30.0)
        _token_cache[key] = (str(token), time.time() + ttl)
        _logger.info("OAuth2 token acquired from %s (ttl %.0fs)", cred.token_url, ttl)
        return str(token)


def clear_token_cache() -> None:
    """清空 token 缓存（测试用）。"""
    with _token_lock:
        _token_cache.clear()


# ---------------------------------------------------------------------------
# JSON 点路径解析与断言
# ---------------------------------------------------------------------------


def resolve_json_path(data: Any, path: str) -> Tuple[bool, Any]:
    """自写点路径取值：``$.a.b[0].c``；不存在返回 (False, None)。"""
    if not path.startswith("$"):
        raise ValueError(f"断言路径 `{path}` 应以 $ 开头（如 $.code）")

    current = data
    i = 1
    while i < len(path):
        char = path[i]
        if char == ".":
            i += 1
            j = i
            while j < len(path) and path[j] not in ".[":
                j += 1
            key = path[i:j]
            if key == "" or not isinstance(current, dict) or key not in current:
                return False, None
            current = current[key]
            i = j
        elif char == "[":
            j = path.find("]", i)
            if j == -1:
                raise ValueError(f"断言路径 `{path}` 缺少 ]")
            index_text = path[i + 1 : j].strip()
            if not index_text.isdigit():
                raise ValueError(f"断言路径 `{path}` 的数组下标必须是数字")
            index = int(index_text)
            if not isinstance(current, list) or index >= len(current):
                return False, None
            current = current[index]
            i = j + 1
        else:
            raise ValueError(f"断言路径 `{path}` 在第 {i + 1} 个字符处无法解析")
    return True, current


def _check_text(actual: Any) -> str:
    if isinstance(actual, bool):
        return "true" if actual else "false"
    if actual is None:
        return "null"
    if isinstance(actual, (dict, list)):
        return json.dumps(actual, ensure_ascii=False)
    return str(actual)


def _run_json_check(payload: Any, check: JsonCheck) -> Dict[str, Any]:
    """执行单条断言，返回 {path, op, expected, actual, passed, error}。"""
    result: Dict[str, Any] = {
        "path": check.path,
        "op": check.op,
        "expected": check.value,
        "actual": None,
        "passed": False,
        "error": None,
    }
    try:
        found, actual = resolve_json_path(payload, check.path)
    except ValueError as exc:
        result["error"] = str(exc)
        return result

    result["actual"] = _check_text(actual) if found else None

    if check.op == "exists":
        result["passed"] = found
        if not found:
            result["error"] = f"{check.path} 不存在"
        return result

    if not found:
        result["error"] = f"{check.path} 不存在"
        return result

    expected = check.value if check.value is not None else ""
    if check.op == "equals":
        result["passed"] = _check_text(actual) == expected
    elif check.op == "not_equals":
        result["passed"] = _check_text(actual) != expected
    elif check.op == "contains":
        result["passed"] = expected in _check_text(actual)
    elif check.op == "regex":
        try:
            result["passed"] = re.search(expected, _check_text(actual)) is not None
        except re.error as exc:
            result["error"] = f"正则表达式无效: {exc}"
            return result
    elif check.op in ("gt", "lt"):
        try:
            left, right = float(actual), float(expected)
        except (TypeError, ValueError):
            result["error"] = f"比较大小需要数字（实际 `{_check_text(actual)}`）"
            return result
        result["passed"] = left > right if check.op == "gt" else left < right

    if not result["passed"] and result["error"] is None:
        result["error"] = f"{check.path} 期望 {expected}，实际 {_check_text(actual)}"
    return result


# ---------------------------------------------------------------------------
# 错误转译与脱敏
# ---------------------------------------------------------------------------


def _truncate_text(text: Optional[str], limit: int = 500) -> str:
    text = text or ""
    return text if len(text) <= limit else text[:limit] + "…"


def _translate_http_error(exc: Exception, timeout_seconds: float) -> str:
    """把 httpx 异常转成可操作的中文提示（与执行同处一文件，文案统一）。"""
    if isinstance(exc, httpx.TimeoutException):
        return f"请求超时（超过 {timeout_seconds:g} 秒未完成）"
    if isinstance(exc, httpx.TooManyRedirects):
        return "重定向次数超过上限（可在请求选项里调大或关闭跟随重定向）"
    if isinstance(exc, httpx.UnsupportedProtocol):
        return f"URL 协议不受支持（仅支持 http/https）：{exc}"
    if isinstance(exc, httpx.ConnectError):
        detail = str(exc)
        lowered = detail.lower()
        if "getaddrinfo" in lowered or "name or service not known" in lowered or "nodename nor servname" in lowered:
            return f"无法解析主机名（请检查域名/网络/DNS）：{_truncate_text(detail, 300)}"
        if "refused" in lowered or "10061" in lowered:
            return f"连接被拒绝（目标主机端口无服务监听或防火墙拦截）：{_truncate_text(detail, 300)}"
        if "certificate" in lowered or "ssl" in lowered or "tls" in lowered:
            return (
                "TLS 证书校验失败（自签或内网证书可在请求选项里关闭 verify_tls）："
                f"{_truncate_text(detail, 300)}"
            )
        return f"无法建立连接：{_truncate_text(detail, 300)}"
    # 其余 httpx.HTTPError 与非 httpx 异常共用同一兜底文案
    return f"请求失败（{type(exc).__name__}）：{_truncate_text(str(exc), 300)}"


def _redact_headers(headers: Dict[str, str], secret_keys: Sequence[str]) -> Dict[str, str]:
    """脱敏响应/请求头：Authorization 恒脱敏，另有任务标记的 secret 头。"""
    secret_lower = {k.lower() for k in secret_keys}
    redacted: Dict[str, str] = {}
    for key, value in headers.items():
        if key.lower() == "authorization" or key.lower() in secret_lower:
            redacted[key] = REDACTED
        else:
            redacted[key] = value
    return redacted


# ---------------------------------------------------------------------------
# 请求构造（执行与预览/测试共用）
# ---------------------------------------------------------------------------


class RenderedRequest(BaseModel):
    """渲染后的请求（发送与预览共用同一份结构）。"""

    model_config = ConfigDict(arbitrary_types_allowed=True)

    method: str
    url: str
    headers: Dict[str, str]
    query: Dict[str, str]
    body_mode: str
    body_text: Optional[str] = None
    json_body: Any = None
    form: List[Tuple[str, str]] = Field(default_factory=list)
    multipart: List[Tuple[str, str]] = Field(default_factory=list)
    content_type: Optional[str] = None
    timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS
    verify_tls: bool = True
    follow_redirects: bool = True
    max_redirects: int = 5
    auth_mode: str = "none"


def _render_kv(items: Sequence[KVItem], values: Dict[str, str], names: Sequence[str]) -> List[KVItem]:
    rendered: List[KVItem] = []
    for item in items:
        if not item.enabled or not item.key:
            continue
        rendered.append(
            KVItem(
                key=render_vars(item.key, values, names),
                value=render_vars(item.value, values, names),
                enabled=True,
                secret=item.secret,
            )
        )
    return rendered


def render_http_request(
    spec: HttpRequestSpec,
    values: Dict[str, str],
    var_names: Optional[Sequence[str]] = None,
    credential_name: Optional[str] = None,
    redact: bool = False,
) -> RenderedRequest:
    """渲染请求规格 → RenderedRequest（不发送）。

    ``redact=True`` 时把 Authorization / ``secret=true`` 的值替换为 ``***``
    （预览与日志用；实际发送用 redact=False 的那一份）。
    """
    names = list(var_names or [])
    headers: Dict[str, str] = {}
    secret_headers: List[str] = []
    for item in _render_kv(spec.headers, values, names):
        headers[item.key] = item.value
        if item.secret:
            secret_headers.append(item.key)

    query: Dict[str, str] = {}
    secret_query: List[str] = []
    for item in _render_kv(spec.query, values, names):
        query[item.key] = item.value
        if item.secret:
            secret_query.append(item.key)

    # 命名凭证：先展开成请求头/查询参数（含 secret 标记），再定稿 RenderedRequest
    # （pydantic 校验会拷贝 dict，构造后再改本地 dict 不会生效）
    if spec.auth.type == "credential" and credential_name:
        cred = get_credential(credential_name)
        if isinstance(cred, ApiKeyCredential):
            if cred.in_ == "header":
                headers[cred.key] = cred.value
                secret_headers.append(cred.key)
            else:
                query[cred.key] = cred.value
                secret_query.append(cred.key)

    rendered = RenderedRequest(
        method=spec.method,
        url=render_vars(spec.url, values, names),
        headers=headers,
        query=query,
        body_mode=spec.body.mode,
        timeout_seconds=spec.options.timeout_seconds,
        verify_tls=spec.options.verify_tls,
        follow_redirects=spec.options.follow_redirects,
        max_redirects=spec.options.max_redirects,
        auth_mode="credential" if spec.auth.type == "credential" else "none",
    )

    if spec.body.mode == "json":
        rendered.body_text = render_vars(spec.body.json_text, values, names)
    elif spec.body.mode == "text":
        rendered.body_text = render_vars(spec.body.text, values, names)
        rendered.content_type = spec.body.content_type or "text/plain"
    elif spec.body.mode == "form":
        rendered.form = [
            (item.key, item.value) for item in _render_kv(spec.body.form, values, names)
        ]
    elif spec.body.mode == "multipart":
        rendered.multipart = [
            (item.key, item.value)
            for item in _render_kv(spec.body.multipart, values, names)
        ]

    if redact:
        rendered.headers = _redact_headers(rendered.headers, secret_headers)
        rendered.query = _redact_headers(rendered.query, secret_query)
        if rendered.body_text:
            rendered.body_text = _redact_body(rendered.body_text)
    return rendered


def _redact_body(text: str) -> str:
    """粗粒度脱敏请求体里的密文样式键值（尽力而为，非保证）。"""
    return re.sub(
        r'("(?:password|passwd|secret|token|client_secret|api_key)"\s*:\s*)"[^"]*"',
        rf"\1\"{REDACTED}\"",
        text,
        flags=re.IGNORECASE,
    )


def _new_client(request: RenderedRequest) -> httpx.Client:
    """按任务配置建客户端：TLS 校验 / 重定向策略是 Client 级参数。"""
    return httpx.Client(
        verify=request.verify_tls,
        follow_redirects=request.follow_redirects,
        max_redirects=request.max_redirects,
    )


def _pairs_to_mapping(pairs: Sequence[Tuple[str, str]]) -> Dict[str, Any]:
    """``[(key, value)]`` → ``{key: value}``。

    httpx 0.28 只接受 Mapping（旧版可传列表），重复键累成列表以保留多次提交
    的语义（urlencode 会展开 list 值）。
    """
    mapping: Dict[str, Any] = {}
    for key, value in pairs:
        if key in mapping:
            if isinstance(mapping[key], list):
                mapping[key].append(value)
            else:
                mapping[key] = [mapping[key], value]
        else:
            mapping[key] = value
    return mapping


def _request_kwargs(request: RenderedRequest, auth: Optional[httpx.Auth]) -> Dict[str, Any]:
    """RenderedRequest → httpx 请求参数（执行与测试共用，行为一致）。"""
    kwargs: Dict[str, Any] = {
        "method": request.method,
        "url": request.url,
        "headers": request.headers or None,
        "params": request.query or None,
        "timeout": request.timeout_seconds,
    }
    if auth is not None:
        kwargs["auth"] = auth

    if request.body_mode == "json" and request.body_text:
        try:
            kwargs["json"] = json.loads(request.body_text)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"请求体不是合法 JSON：{exc}") from exc
    elif request.body_mode == "text":
        kwargs["content"] = (request.body_text or "").encode("utf-8")
        kwargs["headers"] = {
            **(request.headers or {}),
            "Content-Type": request.content_type or "text/plain",
        }
    elif request.body_mode == "form" and request.form:
        kwargs["data"] = _pairs_to_mapping(request.form)
    elif request.body_mode == "multipart" and request.multipart:
        kwargs["files"] = [(key, (None, value)) for key, value in request.multipart]

    return kwargs


# ---------------------------------------------------------------------------
# 发送与成功判定
# ---------------------------------------------------------------------------


class _BearerAuth(httpx.Auth):
    """Bearer 认证（httpx 0.28 起移除了 ``BearerAuth``，这里自实现）。

    走 ``auth_flow`` 而非在渲染期直接写 header：与 ``BasicAuth`` 行为一致，
    预览出的请求头里不出现真实密钥，也就不存在脱敏遗漏。
    """

    def __init__(self, token: str):
        self.token = token

    def auth_flow(self, request: httpx.Request):
        if self.token:
            request.headers["Authorization"] = f"Bearer {self.token}"
        yield request


def _build_auth(cred: Optional[ApiCredentialSpec]) -> Optional[httpx.Auth]:
    if isinstance(cred, BasicCredential):
        return httpx.BasicAuth(cred.username, cred.password)
    if isinstance(cred, BearerCredential):
        return _BearerAuth(cred.token)
    if isinstance(cred, OAuth2ClientCredentials):
        return _BearerAuth(_fetch_oauth_token(cred))
    return None


def _elapsed_ms(start: float) -> int:
    return round((time.monotonic() - start) * 1000)


def _body_and_checks(
    spec: HttpRequestSpec, response: httpx.Response
) -> Tuple[Any, Optional[str], bool, Dict[str, Any], bool]:
    """解析响应体 + 执行 JSON 断言。

    返回 ``(留档 body, 完整文本, 是否截断, verify 结果, 状态码是否通过)``；
    断言针对 **完整**响应体执行（截断只影响留档，不影响判定）。
    """
    limit = max(spec.response.truncate_kb, 0) * 1024
    raw = response.content
    full_text = response.text
    truncated = limit > 0 and len(raw) > limit
    text = full_text[:limit] if truncated else full_text

    checks: List[Dict[str, Any]] = []
    payload: Any = None
    parse_error: Optional[str] = None
    if text.strip():
        try:
            payload = json.loads(full_text)
        except (TypeError, ValueError) as exc:
            parse_error = f"响应体不是合法 JSON（{exc}）"

    for check in spec.verify.json_checks:
        if not check.enabled:
            continue
        if payload is None:
            checks.append(
                {
                    "path": check.path,
                    "op": check.op,
                    "expected": check.value,
                    "actual": None,
                    "passed": False,
                    "error": parse_error or "响应体为空，无法执行 JSON 断言",
                }
            )
            continue
        checks.append(_run_json_check(payload, check))

    ranges = parse_status_codes(spec.verify.status_codes)
    status_ok = any(lo <= response.status_code <= hi for lo, hi in ranges)
    failed = [c for c in checks if not c["passed"]]

    error: Optional[str] = None
    if not status_ok:
        error = (
            f"响应状态码 {response.status_code} 不在允许范围 "
            f"{spec.verify.status_codes} 内；响应摘录: {_truncate_text(text)}"
        )
    elif failed:
        error = (
            f"响应断言不通过（{failed[0].get('error') or failed[0]['path']}）；"
            f"响应摘录: {_truncate_text(text)}"
        )

    verify_result = {
        "passed": status_ok and not failed,
        "checks": checks,
        "error": error,
    }

    if spec.response.store_body == "none":
        stored: Any = None
    elif spec.response.store_body == "text" or parse_error:
        stored = text
    else:
        try:
            stored = json.loads(text)
        except (TypeError, ValueError):
            stored = text

    return stored, text, truncated, verify_result, status_ok


def _build_output(
    spec: HttpRequestSpec,
    request: RenderedRequest,
    credential_name: Optional[str],
    response: httpx.Response,
    elapsed_ms: int,
    stored_body: Any,
    text: str,
    truncated: bool,
    verify_result: Dict[str, Any],
) -> Dict[str, Any]:
    """组装任务输出（落 storage，run 详情页 PrettyJson 直接可读）。"""
    secret_headers = [item.key for item in spec.headers if item.secret]
    secret_query = [item.key for item in spec.query if item.secret]
    cred = get_credential(credential_name) if credential_name else None
    if isinstance(cred, ApiKeyCredential):
        if cred.in_ == "header":
            secret_headers.append(cred.key)
        else:
            secret_query.append(cred.key)

    captured = {}
    # httpx 会把响应头名统一小写；按用户配置的原始大小写回填，便于对照配置
    wanted = {
        name.strip().lower(): name.strip()
        for name in spec.response.capture_headers
        if name.strip()
    }
    for key, value in response.headers.items():
        configured = wanted.get(key.lower())
        if configured:
            captured[configured] = value

    captured = _redact_headers(captured, secret_headers)

    body_preview = request.body_text if request.body_mode in ("json", "text") else None
    if request.body_mode in ("form", "multipart"):
        body_preview = json.dumps(
            dict(request.form or request.multipart), ensure_ascii=False
        )
    if body_preview:
        body_preview = _truncate_text(_redact_body(body_preview), 2000)

    return {
        "request": {
            "method": request.method,
            "url": request.url,
            "headers": _redact_headers(request.headers, secret_headers),
            "query": _redact_headers(request.query, secret_query),
            "body_preview": body_preview,
            "auth": (
                describe_credential(credential_name, cred).get("summary")
                if cred and credential_name
                else None
            ),
        },
        "status_code": response.status_code,
        "elapsed_ms": elapsed_ms,
        "response_headers": captured,
        "body": stored_body,
        "body_bytes": len(response.content),
        "body_truncated": truncated,
        "verify": verify_result,
    }


def execute_http_task(
    spec: HttpRequestSpec,
    credential_name: Optional[str],
    values: Dict[str, str],
    var_names: Optional[Sequence[str]] = None,
) -> Dict[str, Any]:
    """执行一次 HTTP 任务（同步阻塞，调用方负责放线程池）。

    返回任务输出 dict（见 ``_build_output``）；**成功判定不通过时抛
    ValueError**（error 指明失败断言/状态码 + 响应摘录），由任务框架记为
    run FAILED 并触发通知链（同 SQL 任务的报错路径）。
    """
    request = render_http_request(spec, values, var_names, credential_name)
    start = time.monotonic()
    cred = get_credential(credential_name) if request.auth_mode == "credential" else None
    auth = _build_auth(cred)

    try:
        with _new_client(request) as client:
            response = client.request(**_request_kwargs(request, auth))
    except httpx.HTTPError as exc:
        raise ValueError(
            _translate_http_error(exc, request.timeout_seconds)
        ) from exc
    elapsed_ms = _elapsed_ms(start)

    stored_body, text, truncated, verify_result, _status_ok = _body_and_checks(
        spec, response
    )
    output = _build_output(
        spec,
        request,
        credential_name,
        response,
        elapsed_ms,
        stored_body,
        text,
        truncated,
        verify_result,
    )
    if not verify_result["passed"]:
        raise HttpVerifyError(verify_result["error"] or "响应断言不通过", output)
    return output


class HttpVerifyError(Exception):
    """成功判定不通过：携带完整输出（调用方可先记日志再抛出）。"""

    def __init__(self, message: str, output: Dict[str, Any]):
        super().__init__(message)
        self.output = output


def test_http_request(
    spec: HttpRequestSpec,
    credential_name: Optional[str],
    values: Dict[str, str],
    var_names: Optional[Sequence[str]] = None,
) -> Dict[str, Any]:
    """测试请求：真实发一次，失败也返回结果（同 test_connection 约定）。

    返回 ``{"ok": bool, "elapsed_ms": int, "error": str|None, "preview": {...},
    "status_code": int|None, "output": {...}|None}``。
    """
    try:
        request = render_http_request(spec, values, var_names, credential_name, redact=True)
    except ValueError as exc:
        return {
            "ok": False,
            "elapsed_ms": 0,
            "error": str(exc),
            "preview": None,
            "status_code": None,
            "output": None,
        }

    try:
        output = execute_http_task(spec, credential_name, values, var_names)
        return {
            "ok": True,
            "elapsed_ms": output["elapsed_ms"],
            "error": None,
            "preview": request.model_dump(),
            "status_code": output["status_code"],
            "output": output,
        }
    except HttpVerifyError as exc:
        return {
            "ok": False,
            "elapsed_ms": exc.output.get("elapsed_ms", 0),
            "error": str(exc),
            "preview": request.model_dump(),
            "status_code": exc.output.get("status_code"),
            "output": exc.output,
        }
    except ValueError as exc:
        return {
            "ok": False,
            "elapsed_ms": 0,
            "error": str(exc),
            "preview": request.model_dump(),
            "status_code": None,
            "output": None,
        }
    except Exception as exc:  # 兜底：测试端点不应 500
        _logger.warning("HTTP test request failed unexpectedly", exc_info=True)
        return {
            "ok": False,
            "elapsed_ms": 0,
            "error": _translate_http_error(exc, spec.options.timeout_seconds),
            "preview": request.model_dump(),
            "status_code": None,
            "output": None,
        }
