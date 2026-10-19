"""ui_pipelines 路由：界面定义 SQL/存储过程任务的增删改查、预览渲染、补数回填。

任务定义存 DB（ui_pipelines 表），保存后立即注册/重建进调度器（免重启）；
运行、暂停、历史等操作复用通用 /pipelines 路由（UI 任务与代码任务一视同仁）。
"""

import json
import logging
from datetime import date, timedelta
from typing import Any, Dict, Optional

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from flowdeck.config import settings
from flowdeck.database import repository
from flowdeck.orchestrator import orchestrator
from flowdeck.pipeline.schedule import build_schedule_triggers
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
    apply_ui_pipeline,
    parse_cron_lines,
    remove_ui_pipeline,
    run_backfill,
)

router = APIRouter(prefix="/ui-pipelines", tags=["UI Pipelines"])

_logger = logging.getLogger(__name__)

_ID_PATTERN = r"^[A-Za-z_][A-Za-z0-9_]*$"


class UIPipelineInput(BaseModel):
    """UI 任务定义（创建时需 id，更新时无需）。"""

    id: Optional[str] = Field(default=None, pattern=_ID_PATTERN)
    name: str
    description: Optional[str] = None
    task_type: str = "sql"
    """sql = 直接执行 T-SQL 脚本；procedure = 调用存储过程"""
    sql_text: str
    params: Optional[Dict[str, Any]] = None
    """存储过程参数（procedure 类型生效）；字符串值支持 ${data_date} 等时间变量"""
    datasource: str
    cron: Optional[str] = None
    """5 段式 cron，每行一个；空 = 无定时触发（纯手动）。兼容旧版；
    与 schedule 二选一，同时提供时以 schedule 为准并拒绝请求"""
    schedule: Optional[Dict[str, Any]] = None
    """通用调度配置：{"type":"cron","cron":"0 7 * * *" 或 [表达式,...]} /
    {"type":"interval","hours":2} / {"type":"date","run_at":"YYYY-MM-DD HH:mm:ss"}"""
    timeout_seconds: Optional[float] = Field(default=None, gt=0)
    retries: int = Field(default=0, ge=0)
    retry_delay: float = Field(default=0.0, ge=0)
    enabled: bool = True


def _validate_input(data: UIPipelineInput) -> None:
    """创建/更新共用的业务校验（pydantic 已覆盖格式类校验）。"""
    if data.task_type not in ("sql", "procedure"):
        raise HTTPException(status_code=422, detail="任务类型必须是 sql 或 procedure")

    if not data.sql_text.strip():
        raise HTTPException(
            status_code=422, detail="SQL 脚本 / 存储过程名不能为空"
        )

    if data.datasource not in settings.datasources:
        raise HTTPException(
            status_code=422,
            detail=(
                f"数据源 `{data.datasource}` 未定义；"
                "请在配置文件 datasources 段先配置连接串"
            ),
        )

    try:
        parse_cron_lines(data.cron)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=f"cron 表达式无效: {exc}") from exc

    if data.schedule is not None and (data.cron or "").strip():
        raise HTTPException(
            status_code=422, detail="schedule 与 cron 只能填一种（schedule 优先）"
        )
    if data.schedule is not None:
        try:
            build_schedule_triggers(data.schedule, base_id="validate")
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=f"调度配置无效: {exc}") from exc


def _row_to_fields(data: UIPipelineInput) -> Dict[str, Any]:
    return {
        "name": data.name.strip(),
        "description": data.description,
        "task_type": data.task_type,
        "sql_text": data.sql_text,
        "params_json": (
            json.dumps(data.params, ensure_ascii=False) if data.params else None
        ),
        "datasource": data.datasource,
        "cron": data.cron,
        "schedule_json": (
            json.dumps(data.schedule, ensure_ascii=False) if data.schedule else None
        ),
        "timeout_seconds": data.timeout_seconds,
        "retries": data.retries,
        "retry_delay": data.retry_delay,
        "enabled": data.enabled,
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
        "cron": row.cron,
        "schedule": json.loads(row.schedule_json) if row.schedule_json else None,
        "timeout_seconds": row.timeout_seconds,
        "retries": row.retries,
        "retry_delay": row.retry_delay,
        "enabled": row.enabled,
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
    - 手动动作不受 UI 暂停影响（与「立即运行」一致）。
    """
    row = repository.get_ui_pipeline(pipeline_id)
    if row is None:
        raise HTTPException(status_code=404, detail=f"任务 {pipeline_id} 不存在")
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
