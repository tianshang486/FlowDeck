"""UI 任务动态注册：DB 行 → Pipeline 对象 → 调度器热更新（改完即生效，免重启）。

- 启动时 ``load_ui_pipelines()`` 从 DB 加载全部启用任务；
- 界面增/改/删通过 ``apply_ui_pipeline`` / ``remove_ui_pipeline`` 实时生效；
- 运行参数模型 ``UIPipelineParams``：手动运行 / 补数传入的 params 全部
  作为时间变量覆盖（如 ``{"data_date": "2026-10-01"}``）。
"""

import asyncio
import json
import logging
from typing import Any, Dict, List, Optional

from apscheduler.triggers.cron import CronTrigger
from pydantic import BaseModel, ConfigDict

from flowdeck.config import settings
from flowdeck.database import models, repository
from flowdeck.orchestrator import orchestrator
from flowdeck.pipeline.schedule import build_schedule_triggers
from flowdeck.pipeline.pipeline import Pipeline
from flowdeck.pipeline.task import task as task_decorator
from flowdeck.logger import get_logger
from flowdeck.tasks.sql_executor import execute_sql_task, resolve_conn_str

_logger = logging.getLogger(__name__)


class UIPipelineParams(BaseModel):
    """UI 任务的运行参数：全部作为时间变量覆盖传入。

    ``data_date`` 显式声明（补数最常用）；其余键经 extra=allow 透传。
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


def build_ui_pipeline(row: models.UIPipeline) -> Pipeline:
    """把 DB 行构建为可注册的 Pipeline 对象（不落调度器）。

    配置不合法（cron 表达式错误、数据源未定义等）时抛 ValueError，
    由调用方决定报错方式（API → 422；启动加载 → 跳过并记日志）。
    """
    if row.task_type not in ("sql", "procedure"):
        raise ValueError(f"任务类型 `{row.task_type}` 无效（应为 sql 或 procedure）")

    raw = settings.datasources.get(row.datasource)
    if not raw:
        raise ValueError(
            f"数据源 `{row.datasource}` 未在配置文件 datasources 段定义"
        )
    conn_str = resolve_conn_str(raw)  # 模板 DatasourceSpec → 最终连接串；str 原样

    task_type = row.task_type
    sql_text = row.sql_text
    sp_params = _parse_sp_params(row.params_json) if task_type == "procedure" else {}

    def _run(*, params: Optional[UIPipelineParams] = None):
        # 手动运行/补数传入的 params 全部作为时间变量覆盖
        overrides: Dict[str, str] = {}
        if params is not None:
            overrides = {
                key: str(value)
                for key, value in params.model_dump(exclude_none=True).items()
            }

        result = execute_sql_task(conn_str, task_type, sql_text, sp_params, overrides or None)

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

    _run.__name__ = row.id
    _run.__doc__ = row.description or row.name

    sql_task = task_decorator(_run)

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

    return Pipeline(
        id=row.id,
        name=row.name,
        description=row.description or row.name,
        tasks=[sql_task],
        triggers=triggers,
        timeout_seconds=row.timeout_seconds if row.timeout_seconds and row.timeout_seconds > 0 else None,
        params=UIPipelineParams,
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
