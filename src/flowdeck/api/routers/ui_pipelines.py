"""ui_pipelines 路由：界面定义任务（sql/procedure/http/python）的增删改查、
预览渲染、补数回填。

任务定义存 DB（ui_pipelines 表），保存后立即注册/重建进调度器（免重启）；
运行、暂停、历史等操作复用通用 /pipelines 路由（UI 任务与代码任务一视同仁）。
HTTP 请求的试跑/渲染/凭证列表见 ``ui_task_tools`` 路由。
"""

import json
import logging
from datetime import date, timedelta
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field, ValidationError

from flowdeck.config import settings
from flowdeck.database import repository
from flowdeck.orchestrator import orchestrator
from flowdeck.pipeline.schedule import build_schedule_triggers
from flowdeck.tasks.http_executor import (
    HttpRequestSpec,
    validate_request_spec,
    validation_error_summary,
)
from flowdeck.tasks.paramdefs import parse_param_defs
from flowdeck.tasks.python_executor import check_script
from flowdeck.tasks.sql_executor import (
    MSSQL_INSTALL_HINT,
    PEP249_DRIVERS,
    _url_drivername,
    datasource_driver_info,
    render_task_sql,
    resolve_conn_str,
    sqlalchemy_dialect_installed,
    test_connection,
)
from flowdeck.tasks.ui_registry import (
    SQL_TASK_TYPES,
    TASK_TYPES,
    apply_ui_pipeline,
    parse_cron_lines,
    remove_ui_pipeline,
    run_backfill,
)

router = APIRouter(prefix="/ui-pipelines", tags=["UI Pipelines"])

_logger = logging.getLogger(__name__)

_ID_PATTERN = r"^[A-Za-z_][A-Za-z0-9_]*$"


class UIPipelineInput(BaseModel):
    """UI 任务定义（创建时需 id，更新时无需）。

    ``sql_text`` 是「任务主体文本」：sql=T-SQL 脚本、procedure=存储过程名、
    python=脚本源码、http 留空（http 的请求规格在 ``request`` 里）。
    """

    id: Optional[str] = Field(default=None, pattern=_ID_PATTERN)
    name: str
    description: Optional[str] = None
    task_type: str = "sql"
    """sql / procedure / http / python"""
    sql_text: str
    params: Optional[Dict[str, Any]] = None
    """存储过程参数（procedure 类型生效）；字符串值支持 ${data_date} 等时间变量"""
    datasource: str = ""
    """数据源名称（sql / procedure 使用；http / python 必须留空）"""
    credential: Optional[str] = None
    """API 凭证名称（http 且认证方式为 credential 时必填；不存密钥）"""
    request: Optional[Dict[str, Any]] = None
    """HTTP 请求规格（http 类型必填，见 tasks/http_executor.py 的 schema）"""
    param_defs: Optional[List[Dict[str, Any]]] = None
    """动态参数定义（四类任务共用）：[{name, default, required, description}]"""
    cron: Optional[str] = None
    """5 段式 cron，每行一个；空 = 无定时触发（纯手动）。兼容旧版；
    与 schedule 二选一，同时提供时以 schedule 为准并拒绝请求"""
    schedule: Optional[Dict[str, Any]] = None
    """通用调度配置：{"type":"cron","cron":"0 7 * * *" 或 [表达式,...]} /
    {"type":"interval","hours":2} / {"type":"date","run_at":"YYYY-MM-DD HH:mm:ss"}"""
    timeout_seconds: Optional[float] = Field(default=None, gt=0)
    retries: int = Field(default=0, ge=0)
    retry_delay: float = Field(default=0.0, ge=0)
    concurrency: Optional[str] = "skip"
    """并发策略：parallel / skip（默认）/ cancel_previous"""
    enabled: bool = True
    notify_enabled: bool = False
    """执行成功后把结果直发企业微信机器人（与「通知规则」的状态通知相互独立）"""
    notify_webhook: Optional[str] = None
    """企业微信群机器人 webhook 地址（只给本任务用）"""
    notify_format: str = "auto"
    """消息格式：auto（结构化结果用 markdown）/ markdown / text"""
    notify_template: Optional[str] = None
    """通知正文模板（支持 ${占位符}；空 = 内置标准版式）"""
    notify_empty_policy: str = "ignore"
    """结果为空时：ignore = 不发送；warn = 发送空结果告警"""
    notify_image_enabled: bool = True
    """表格类结果转图片发送（默认开启；图片不可用时自动退回文字）"""


def _fail(detail: str) -> None:
    raise HTTPException(status_code=422, detail=detail)


def _parse_request_input(data: UIPipelineInput) -> HttpRequestSpec:
    """校验并解析请求规格（http 类型专用）；不合法转 422。"""
    if not data.request:
        _fail("HTTP 任务缺少请求配置（request）")
    try:
        return HttpRequestSpec.model_validate(data.request)
    except ValidationError as exc:
        _fail(f"请求配置无效（{validation_error_summary(exc)}）")


def _validate_input(data: UIPipelineInput) -> None:
    """创建/更新共用的业务校验（pydantic 已覆盖格式类校验）。

    类型矩阵：「禁止」的字段非空即 422（带中文原因），避免出现两套
    自相矛盾的配置（如 HTTP 任务里再挂数据源）。
    """
    if data.task_type not in TASK_TYPES:
        _fail(f"任务类型必须是 {' / '.join(TASK_TYPES)} 之一")

    if (data.concurrency or "skip") not in ("parallel", "skip", "cancel_previous"):
        _fail("并发策略必须是 parallel / skip / cancel_previous 之一")

    if (data.notify_format or "auto") not in ("auto", "markdown", "text"):
        _fail("通知格式必须是 auto / markdown / text 之一")
    if (data.notify_empty_policy or "ignore") not in ("ignore", "warn"):
        _fail("空结果策略必须是 ignore / warn 之一")
    notify_webhook = (data.notify_webhook or "").strip()
    if notify_webhook and not notify_webhook.startswith(("http://", "https://")):
        _fail("企业微信机器人 webhook 必须是 http(s) 地址")
    if data.notify_enabled and not notify_webhook:
        _fail("启用结果通知时必须填写企业微信机器人 webhook")

    if data.task_type in SQL_TASK_TYPES:
        if not data.sql_text.strip():
            _fail("SQL 脚本 / 存储过程名不能为空")
        if data.datasource not in settings.datasources:
            _fail(
                f"数据源 `{data.datasource}` 未定义；"
                "请在配置文件 datasources 段先配置连接串"
            )
        if (data.credential or "").strip():
            _fail("SQL / 存储过程任务不支持 API 凭证（credential 请留空）")
        if data.request:
            _fail("SQL / 存储过程任务不支持请求配置（request 请留空）")
    elif data.task_type == "http":
        if (data.datasource or "").strip():
            _fail("HTTP 任务不使用数据源（datasource 请留空）")
        if data.sql_text.strip():
            _fail("HTTP 任务不使用脚本正文（sql_text 请留空）")
        if data.params:
            _fail("HTTP 任务的查询参数请在请求配置里填写（params 请留空）")

        spec = _parse_request_input(data)
        credential = (data.credential or "").strip() or None
        if spec.auth.type == "credential":
            if not credential:
                _fail("认证方式为「使用凭证」时必须选择凭证")
            if credential not in settings.api_credentials:
                _fail(
                    f"凭证 `{credential}` 未定义；"
                    "请在配置文件 api_credentials 段先配置"
                )
        elif credential:
            _fail("认证方式为「无认证」时请清空凭证（credential 请留空）")
        try:
            validate_request_spec(spec, credential)
        except ValueError as exc:
            _fail(str(exc))
    else:  # python
        if (data.datasource or "").strip():
            _fail("Python 任务不使用数据源（datasource 请留空）")
        if (data.credential or "").strip():
            _fail("Python 任务不支持 API 凭证（credential 请留空）")
        if data.request:
            _fail("Python 任务不支持请求配置（request 请留空）")
        if data.params:
            _fail("Python 任务的参数请在参数定义里声明（params 请留空）")
        try:
            check_script(data.sql_text, data.id or "ui-task")
        except ValueError as exc:
            _fail(str(exc))

    if data.param_defs is not None:
        try:
            parse_param_defs(json.dumps(data.param_defs, ensure_ascii=False))
        except ValueError as exc:
            _fail(str(exc))

    try:
        parse_cron_lines(data.cron)
    except ValueError as exc:
        _fail(f"cron 表达式无效: {exc}")

    if data.schedule is not None and (data.cron or "").strip():
        _fail("schedule 与 cron 只能填一种（schedule 优先）")
    if data.schedule is not None:
        try:
            build_schedule_triggers(data.schedule, base_id="validate")
        except ValueError as exc:
            _fail(f"调度配置无效: {exc}")


def _row_to_fields(data: UIPipelineInput) -> Dict[str, Any]:
    """输入 → DB 列（按类型归一化：非本类型字段一律清空，保持语义单源）。"""
    task_type = data.task_type
    request_json: Optional[str] = None
    if task_type == "http" and data.request:
        # 按 model 落库（补全默认值 / 丢掉未知键），存进去的即运行时读到的
        request_json = HttpRequestSpec.model_validate(data.request).model_dump_json(
            by_alias=True
        )
    credential = (data.credential or "").strip() or None
    return {
        "name": data.name.strip(),
        "description": data.description,
        "task_type": task_type,
        "sql_text": data.sql_text if task_type != "http" else "",
        "params_json": (
            json.dumps(data.params, ensure_ascii=False) if data.params else None
        ),
        "datasource": data.datasource if task_type in SQL_TASK_TYPES else "",
        "credential": credential if task_type == "http" else None,
        "request_json": request_json,
        "param_defs_json": (
            json.dumps(data.param_defs, ensure_ascii=False) if data.param_defs else None
        ),
        "cron": data.cron,
        "schedule_json": (
            json.dumps(data.schedule, ensure_ascii=False) if data.schedule else None
        ),
        "timeout_seconds": data.timeout_seconds,
        "retries": data.retries,
        "retry_delay": data.retry_delay,
        "concurrency": data.concurrency or "skip",
        "enabled": data.enabled,
        "notify_enabled": data.notify_enabled,
        "notify_webhook": (data.notify_webhook or "").strip() or None,
        "notify_format": data.notify_format or "auto",
        "notify_template": (data.notify_template or "").strip() or None,
        "notify_empty_policy": data.notify_empty_policy or "ignore",
        "notify_image_enabled": data.notify_image_enabled,
    }


def _serialize_row(row) -> Dict[str, Any]:
    return {
        "id": row.id,
        "name": row.name,
        "description": row.description,
        "task_type": row.task_type,
        "sql_text": row.sql_text,
        "params": json.loads(row.params_json) if row.params_json else None,
        "datasource": row.datasource,
        "credential": row.credential,
        "request": json.loads(row.request_json) if row.request_json else None,
        "param_defs": json.loads(row.param_defs_json) if row.param_defs_json else None,
        "cron": row.cron,
        "schedule": json.loads(row.schedule_json) if row.schedule_json else None,
        "timeout_seconds": row.timeout_seconds,
        "retries": row.retries,
        "retry_delay": row.retry_delay,
        "concurrency": row.concurrency or "skip",
        "enabled": row.enabled,
        "notify_enabled": bool(row.notify_enabled),
        "notify_webhook": row.notify_webhook or "",
        "notify_format": row.notify_format or "auto",
        "notify_template": row.notify_template or "",
        "notify_empty_policy": row.notify_empty_policy or "ignore",
        "notify_image_enabled": (
            True if row.notify_image_enabled is None else bool(row.notify_image_enabled)
        ),
        "updated_at": row.updated_at,
        "registered": orchestrator.get_pipeline(row.id) is not None,
    }


@router.get("")
def list_ui_pipelines():
    rows = repository.list_ui_pipelines()
    return {"items": [_serialize_row(row) for row in rows]}


@router.get("/datasources")
def list_datasources():
    """数据源列表 + 驱动可用性（连接串/凭证不出配置文件）。

    按 datasource kind 路由判定：
    - mssql（ODBC 连接串 / mssql+pyodbc:// URL）：DRIVER= 对照本机
      pyodbc.drivers()，缺失提示安装系统级 ODBC 驱动；
    - mysql / postgres（SQLAlchemy URL）：pip 驱动 import 可用性判定，
      缺失时下发 install_hint（pip extras 命令）供前端展示；
    - sqlalchemy（其他 URL，通用方言路径）：探测 SQLAlchemy 方言是否已
      注册（支持面由用户 pip 安装的方言包决定），未装时前端引导安装
      对应方言包。
    driver_installed=None = 无法判断，前端不标注（执行失败时执行器
    还有错误转译兜底）。
    """
    import importlib.util

    try:
        import pyodbc

        odbc_installed = {d.lower() for d in pyodbc.drivers()}
        pyodbc_available = True
    except Exception:  # pyodbc 已降级为 extras，未装时 mssql 源按「缺 pyodbc」标注
        odbc_installed = None
        pyodbc_available = False

    items = []
    for name, value in sorted(settings.datasources.items()):
        kind, driver = datasource_driver_info(value)  # 模板/字符串统一入口
        driver_installed: Optional[bool] = None
        install_hint: Optional[str] = None
        if kind == "mssql":
            if not pyodbc_available:
                driver_installed = False
                install_hint = MSSQL_INSTALL_HINT
            elif driver and odbc_installed is not None:
                # pyodbc 在但连接串要求的 ODBC 驱动不在 → False（前端走
                # driverMissingOdbc 文案引导装系统级驱动），hint 留空
                driver_installed = driver.lower() in odbc_installed
        elif kind == "sqlalchemy":
            driver_installed = sqlalchemy_dialect_installed(value)
        else:
            # mysql / postgres 直连路径：按 URL drivername 精确查表（字符串
            # 形态的 kind 路由已保证在表内；模板固定 pymysql / psycopg 3）
            if isinstance(value, str):
                drivername = _url_drivername(value)
            else:
                drivername = (
                    "mysql+pymysql" if value.type == "mysql" else "postgresql+psycopg"
                )
            module_name, _display, install_hint = PEP249_DRIVERS[drivername]
            driver_installed = importlib.util.find_spec(module_name) is not None
        items.append(
            {
                "name": name,
                "kind": kind,
                "driver": driver,
                "driver_installed": driver_installed,
                "install_hint": install_hint,
            }
        )
    return {"datasources": items}


@router.post("/datasources/{name}/test")
def test_datasource(name: str):
    """测试数据源连通性：建立真实连接并执行 SELECT 1（地址/凭证/库存在
    一次验全），错误复用执行路径的中文转译链。

    测试失败返回 200 + ok:false + error 详情（由前端就地展示），区别于
    数据源未定义的 404。
    """
    raw = settings.datasources.get(name)
    if raw is None:
        raise HTTPException(status_code=404, detail=f"数据源 `{name}` 未定义")
    return test_connection(resolve_conn_str(raw))


class PreviewInput(BaseModel):
    task_type: str = "sql"
    sql_text: str
    params: Optional[Dict[str, Any]] = None
    var_overrides: Optional[Dict[str, str]] = None
    """变量覆盖预览（如 {"data_date": "2026-10-01"} 模拟补数渲染结果）"""


@router.post("/preview")
def preview_sql(body: PreviewInput):
    """预览时间变量渲染结果（不连数据库、不执行）。"""
    if body.task_type not in ("sql", "procedure"):
        raise HTTPException(status_code=422, detail="任务类型必须是 sql 或 procedure")
    try:
        script, rendered_params = render_task_sql(
            body.task_type, body.sql_text, body.params, body.var_overrides
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return {"script": script, "params": rendered_params}


@router.post("")
def create_ui_pipeline(data: UIPipelineInput):
    _validate_input(data)

    if not data.id:
        raise HTTPException(status_code=422, detail="创建任务必须提供 id")
    if data.id.startswith("__"):
        raise HTTPException(status_code=422, detail="任务 id 不能以 __ 开头（系统保留）")
    if repository.get_ui_pipeline(data.id) is not None:
        raise HTTPException(status_code=422, detail=f"任务 {data.id} 已存在")
    if orchestrator.get_pipeline(data.id) is not None:
        raise HTTPException(
            status_code=422,
            detail=f"与已注册的 pipeline {data.id} 冲突（代码/YAML 定义的 id 不可复用）",
        )

    row = repository.create_ui_pipeline({"id": data.id, **_row_to_fields(data)})
    try:
        apply_ui_pipeline(row)
    except Exception as exc:
        # DB 已保存但注册失败（如数据源连接串格式问题）：提示用户但保留定义
        raise HTTPException(
            status_code=422, detail=f"任务已保存但注册失败: {exc}"
        ) from exc
    return _serialize_row(row)


@router.put("/{pipeline_id}")
def update_ui_pipeline(pipeline_id: str, data: UIPipelineInput):
    row = repository.get_ui_pipeline(pipeline_id)
    if row is None:
        raise HTTPException(status_code=404, detail=f"任务 {pipeline_id} 不存在")

    _validate_input(data)
    row = repository.update_ui_pipeline(pipeline_id, _row_to_fields(data))
    try:
        apply_ui_pipeline(row)
    except Exception as exc:
        raise HTTPException(
            status_code=422, detail=f"任务已保存但注册失败: {exc}"
        ) from exc
    return _serialize_row(row)


@router.delete("/{pipeline_id}")
def delete_ui_pipeline(pipeline_id: str):
    if repository.get_ui_pipeline(pipeline_id) is None:
        raise HTTPException(status_code=404, detail=f"任务 {pipeline_id} 不存在")

    remove_ui_pipeline(pipeline_id)
    repository.delete_ui_pipeline(pipeline_id)
    return {"deleted": pipeline_id}


class BackfillInput(BaseModel):
    start_date: str
    """起始日期（YYYY-MM-DD，含）"""
    end_date: str
    """结束日期（YYYY-MM-DD，含）"""


MAX_BACKFILL_DAYS = 90
"""单次补数最大天数：防止误操作把区间填成几年一次性压垮数据库"""


def _parse_date(value: str, field: str) -> date:
    try:
        return date.fromisoformat(value.strip())
    except ValueError as exc:
        raise HTTPException(
            status_code=422, detail=f"{field} 格式无效 `{value}`，应为 YYYY-MM-DD"
        ) from exc


@router.post("/{pipeline_id}/backfill")
async def backfill_pipeline(pipeline_id: str, body: BackfillInput):
    """补数/回填：对指定历史日期区间逐日执行任务（每个日期一条 run）。

    - 每日执行时把 ``${data_date}`` 覆盖为该日期（其它变量取默认值）；
    - 各日期严格串行执行（避免同表并发写入冲突）；区间内某个日期失败
      不中断后续日期；
    - 手动动作不受 UI 暂停影响（与「立即运行」一致）；
    - 四类任务都可补数，但语义由任务自己决定：SQL/存储过程按日期重跑数据、
      HTTP 会真的把该日期的请求再发一遍、Python 脚本按其内容产生副作用——
      补数前请确认目标系统支持重复提交（页面同样有该警示）。
    """
    row = repository.get_ui_pipeline(pipeline_id)
    if row is None:
        raise HTTPException(status_code=404, detail=f"任务 {pipeline_id} 不存在")
    if row.task_type not in TASK_TYPES:
        raise HTTPException(
            status_code=422, detail=f"任务类型 `{row.task_type}` 无效，无法补数"
        )
    if not row.enabled:
        raise HTTPException(status_code=422, detail="任务已禁用，请先启用再补数")

    pipeline = orchestrator.get_pipeline(pipeline_id)
    if pipeline is None:
        raise HTTPException(
            status_code=422, detail="任务未注册进调度器，无法补数"
        )

    start = _parse_date(body.start_date, "start_date")
    end = _parse_date(body.end_date, "end_date")
    if end < start:
        raise HTTPException(status_code=422, detail="end_date 不能早于 start_date")
    days = (end - start).days + 1
    if days > MAX_BACKFILL_DAYS:
        raise HTTPException(
            status_code=422,
            detail=f"补数区间过长（{days} 天），单次最多 {MAX_BACKFILL_DAYS} 天",
        )

    dates = [start + timedelta(days=i) for i in range(days)]
    run_backfill(pipeline, dates)
    return {
        "created": len(dates),
        "dates": [d.strftime("%Y-%m-%d") for d in dates],
    }
