"""UI 任务动态注册：DB 行 → Pipeline 对象 → 调度器热更新（改完即生效，免重启）。

- 启动时 ``load_ui_pipelines()`` 从 DB 加载全部启用任务；
- 界面增/改/删通过 ``apply_ui_pipeline`` / ``remove_ui_pipeline`` 实时生效；
- 四类任务：``sql`` / ``procedure`` / ``http`` / ``python``，按 task_type 分派
  到各自的执行器（``sql_executor`` / ``http_executor`` / ``python_executor``）；
- 运行参数模型：任务声明了动态参数（``param_defs_json``）时按定义动态生成
  （``paramdefs.build_param_model``），否则沿用 ``UIPipelineParams``——
  手动运行 / 补数传入的 params 全部作为变量覆盖（如 ``data_date``）。
"""

import asyncio
import json
import logging
from typing import Any, Callable, Dict, List, Optional, Sequence

from apscheduler.triggers.cron import CronTrigger
from pydantic import BaseModel, ConfigDict

from flowdeck.config import settings
from flowdeck.database import models, repository
from flowdeck.orchestrator import orchestrator
from flowdeck.pipeline.schedule import build_schedule_triggers
from flowdeck.pipeline.pipeline import Pipeline
from flowdeck.pipeline.task import task as task_decorator
from flowdeck.logger import get_logger
from flowdeck.tasks.http_executor import (
    HttpRequestSpec,
    HttpVerifyError,
    execute_http_task,
    get_credential,
    parse_request_spec,
    validate_request_spec,
)
from flowdeck.tasks.paramdefs import (
    ParamDef,
    build_param_model,
    ensure_required,
    legacy_params_to_defs,
    param_defaults,
    param_names,
    parse_param_defs,
)
from flowdeck.tasks.python_executor import check_script, execute_python_task
from flowdeck.tasks.sql_executor import execute_sql_task, resolve_conn_str
from flowdeck.tasks.timevars import build_time_vars

_logger = logging.getLogger(__name__)

TASK_TYPES = ("sql", "procedure", "http", "python")

SQL_TASK_TYPES = ("sql", "procedure")


class UIPipelineParams(BaseModel):
    """无自定义参数时的运行参数模型（历史行为保持不变）。

    ``data_date`` 显式声明（补数最常用）；其余键经 extra=allow 透传，
    但只能覆盖内置时间变量（未声明名会被 ``build_time_vars`` 拒绝）。
    """

    model_config = ConfigDict(extra="allow")

    data_date: Optional[str] = None


def parse_cron_lines(cron: Optional[str]) -> List[CronTrigger]:
    """5 段式 cron（每行一个）→ CronTrigger 列表；空配置返回空列表。"""
    lines = [line.strip() for line in (cron or "").splitlines() if line.strip()]
    return [CronTrigger.from_crontab(line) for line in lines]


def _parse_sp_params(params_json: Optional[str]) -> Dict[str, Any]:
    if not params_json:
        return {}
    parsed = json.loads(params_json)
    if not isinstance(parsed, dict):
        raise ValueError("存储过程参数必须是 JSON 对象（键值对）")
    return parsed


def resolve_param_defs(row: models.UIPipeline) -> List[ParamDef]:
    """该任务的动态参数定义：优先 ``param_defs_json``，旧存储过程回落平铺参数。"""
    defs = parse_param_defs(row.param_defs_json)
    if defs:
        return defs
    if row.task_type == "procedure":
        return legacy_params_to_defs(_parse_sp_params(row.params_json))
    return defs


def _extract_overrides(params: Optional[BaseModel]) -> Dict[str, str]:
    """运行/补数传入的参数 → 变量覆盖表（值统一转字符串）。"""
    if params is None:
        return {}
    return {
        key: str(value)
        for key, value in params.model_dump(exclude_none=True).items()
    }


def _resolve_values(
    params: Optional[BaseModel],
    defs: Sequence[ParamDef],
    declared: Dict[str, str],
    names: Sequence[str],
) -> Dict[str, str]:
    """本次运行的最终变量表（含必填校验），三类执行器共用。"""
    values = build_time_vars(
        _extract_overrides(params), declared=declared, declared_names=names
    )
    ensure_required(defs, values)
    return values


def _build_sql_run(
    row: models.UIPipeline,
    conn_str: str,
    defs: Sequence[ParamDef],
    declared: Dict[str, str],
    names: Sequence[str],
) -> Callable:
    task_type = row.task_type
    sql_text = row.sql_text
    sp_params = _parse_sp_params(row.params_json) if task_type == "procedure" else {}

    def _run(*, params: Optional[UIPipelineParams] = None):
        overrides = _extract_overrides(params)
        _resolve_values(params, defs, declared, names)  # 必填校验（渲染前先拦）

        result = execute_sql_task(
            conn_str,
            task_type,
            sql_text,
            sp_params,
            overrides or None,
            var_defaults=declared,
            var_names=names,
        )

        logger = get_logger()
        logger.info("rowcount: %s", result.get("rowcount"))
        if task_type == "procedure" and "result" in result:
            logger.info("procedure result: %s", result["result"])
            for rs in result.get("procedure_output") or []:
                logger.info(
                    "procedure output: %s",
                    dict(zip(rs["columns"], rs["rows"][0])) if rs["rows"] else rs["columns"],
                )
        if task_type != "procedure" and result.get("result_sets"):
            # SQL 脚本返回行的语句（如 SELECT）：日志打行数与首行预览，
            # 完整结果在任务输出数据里（限量 PROC_OUTPUT_ROW_LIMIT 行/集）
            for i, rs in enumerate(result["result_sets"], 1):
                logger.info(
                    "query result %d: %d rows | first row: %s",
                    i,
                    len(rs["rows"]),
                    dict(zip(rs["columns"], rs["rows"][0])) if rs["rows"] else "-",
                )
        return result

    return _run


def _build_http_run(
    spec: HttpRequestSpec,
    credential_name: Optional[str],
    defs: Sequence[ParamDef],
    declared: Dict[str, str],
    names: Sequence[str],
) -> Callable:
    def _run(*, params: Optional[UIPipelineParams] = None):
        values = _resolve_values(params, defs, declared, names)
        logger = get_logger()
        try:
            output = execute_http_task(spec, credential_name, values, names)
        except HttpVerifyError as exc:
            # 判定不通过：输出里含状态码/断言明细/响应摘录，先落日志再上抛
            logger.warning(
                "HTTP verify failed: %s",
                json.dumps(exc.output, ensure_ascii=False, default=str),
            )
            raise ValueError(str(exc)) from exc

        logger.info(
            "HTTP %s %s -> %s (%d ms)",
            output["request"]["method"],
            output["request"]["url"],
            output["status_code"],
            output["elapsed_ms"],
        )
        return output

    return _run


def _build_python_run(
    row: models.UIPipeline,
    defs: Sequence[ParamDef],
    declared: Dict[str, str],
    names: Sequence[str],
) -> Callable:
    script = row.sql_text or ""

    def _run(*, params: Optional[UIPipelineParams] = None):
        values = _resolve_values(params, defs, declared, names)
        return execute_python_task(script, values, row.id, names)

    return _run


def build_ui_pipeline(row: models.UIPipeline) -> Pipeline:
    """把 DB 行构建为可注册的 Pipeline 对象（不落调度器）。

    配置不合法（cron 表达式错误、数据源/凭证未定义、脚本语法错误等）时抛
    ValueError，由调用方决定报错方式（API → 422；启动加载 → 跳过并记日志）。
    """
    if row.task_type not in TASK_TYPES:
        raise ValueError(
            f"任务类型 `{row.task_type}` 无效（应为 {' / '.join(TASK_TYPES)}）"
        )

    defs = resolve_param_defs(row)
    declared = param_defaults(defs)
    names = param_names(defs)

    if row.task_type in SQL_TASK_TYPES:
        raw = settings.datasources.get(row.datasource)
        if not raw:
            raise ValueError(
                f"数据源 `{row.datasource}` 未在配置文件 datasources 段定义"
            )
        conn_str = resolve_conn_str(raw)  # 模板 DatasourceSpec → 连接串；str 原样
        run_fn = _build_sql_run(row, conn_str, defs, declared, names)
    elif row.task_type == "http":
        spec = parse_request_spec(row.request_json)
        if spec is None:
            raise ValueError("HTTP 任务缺少请求配置（request_json）")
        credential_name = row.credential or None
        validate_request_spec(spec, credential_name)
        if spec.auth.type == "credential":
            get_credential(credential_name)  # 未定义 → 注册即报错
        run_fn = _build_http_run(spec, credential_name, defs, declared, names)
    else:  # python：注册期做一次语法预检（运行期渲染后再编译）
        check_script(row.sql_text or "", row.id)
        run_fn = _build_python_run(row, defs, declared, names)

    run_fn.__name__ = row.id
    run_fn.__doc__ = row.description or row.name

    ui_task = task_decorator(
        run_fn,
        retries=row.retries or 0,
        retry_delay=row.retry_delay or 0.0,
    )

    # 调度配置：schedule_json（通用 cron/interval/date）优先，兼容旧版 cron 行
    if row.schedule_json:
        try:
            schedule_config = json.loads(row.schedule_json)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"调度配置 JSON 无效: {exc}") from exc
    else:
        lines = [line.strip() for line in (row.cron or "").splitlines() if line.strip()]
        schedule_config = {"type": "cron", "cron": lines} if lines else None

    triggers = build_schedule_triggers(
        schedule_config, row.id, name=(row.name or row.id)[:20]
    )

    params_model = build_param_model(row.id, defs) if defs else UIPipelineParams

    return Pipeline(
        id=row.id,
        name=row.name,
        description=row.description or row.name,
        tasks=[ui_task],
        triggers=triggers,
        timeout_seconds=row.timeout_seconds if row.timeout_seconds and row.timeout_seconds > 0 else None,
        concurrency=(row.concurrency or "skip"),
        params=params_model,
    )


def apply_ui_pipeline(row: models.UIPipeline) -> Optional[Pipeline]:
    """注册（或重建）UI 任务到调度器：先注销旧定义再注册，改完即生效。

    停用的任务只注销不注册（与启动加载 ``load_ui_pipelines`` 语义一致），
    返回 None 表示未注册。
    """
    orchestrator.unregister_pipeline(row.id)
    if not row.enabled:
        _logger.info("UI pipeline `%s` is disabled, skipped registration", row.id)
        return None
    pipeline = build_ui_pipeline(row)
    orchestrator.register_pipeline(pipeline)
    _logger.info("UI pipeline `%s` applied (triggers: %d)", row.id, len(pipeline.triggers))
    return pipeline


def remove_ui_pipeline(pipeline_id: str) -> bool:
    """从调度器注销 UI 任务（DB 记录由调用方处理）。幂等。"""
    removed = orchestrator.unregister_pipeline(pipeline_id)
    if removed:
        _logger.info("UI pipeline `%s` removed from scheduler", pipeline_id)
    return removed


def load_ui_pipelines() -> int:
    """服务启动时从 DB 加载全部启用的 UI 任务；单个失败不影响其它。"""
    try:
        rows = repository.list_ui_pipelines()
    except Exception:
        _logger.error("Failed to load UI pipelines from database", exc_info=True)
        return 0

    loaded = 0
    for row in rows:
        if not row.enabled:
            continue
        try:
            apply_ui_pipeline(row)
            loaded += 1
        except Exception:
            _logger.error(
                "Failed to register UI pipeline `%s` (skipped)", row.id, exc_info=True
            )

    if loaded:
        _logger.info("Loaded %d UI pipeline(s) from database", loaded)
    return loaded


# ---------------------------------------------------------------------------
# 补数/回填
# ---------------------------------------------------------------------------

_backfill_tasks: set = set()
"""运行中的补数 worker 强引用（asyncio.create_task 只持弱引用，需自持防 GC）"""


async def _backfill_worker(pipeline: Pipeline, dates: List[Any]) -> None:
    """逐日串行执行补数 run；单个日期失败不中断后续日期。"""
    from datetime import datetime

    from flowdeck.orchestrator.executor import MANUAL_TRIGGER_ID, run as run_executor
    from flowdeck.schemas import PipelineRunStatus

    for d in dates:
        var_value = d.strftime("%Y-%m-%d") if hasattr(d, "strftime") else str(d)
        params = {"data_date": var_value}
        pipeline_run = repository.create_pipeline_run(
            pipeline_id=pipeline.id,
            trigger_id=MANUAL_TRIGGER_ID,
            status=PipelineRunStatus.PENDING,
            start_time=datetime.now(),
            reason="backfill",
            input_params=params,
        )
        _logger.info(
            "Backfill run #%d for %s (data_date=%s)",
            pipeline_run.id,
            pipeline.id,
            var_value,
        )
        try:
            await run_executor(
                pipeline,
                trigger=None,
                params=params,
                pipeline_run=pipeline_run,
                reason="backfill",
            )
        except Exception:
            # run() 内部已把任务失败记为 run FAILED；这里兜底防 worker 中断
            _logger.error(
                "Backfill run #%d crashed unexpectedly", pipeline_run.id, exc_info=True
            )
            try:
                repository.update_run_status(
                    pipeline_run.id,
                    PipelineRunStatus.FAILED,
                    end_time=datetime.now(),
                    error="backfill worker crashed",
                )
            except Exception:
                pass


def run_backfill(pipeline: Pipeline, dates: List[Any]) -> None:
    """对日期列表逐日补数：后台串行执行，立即返回（不阻塞 API 请求）。"""
    worker = asyncio.create_task(_backfill_worker(pipeline, dates))
    _backfill_tasks.add(worker)
    worker.add_done_callback(_backfill_tasks.discard)
