"""Pipeline 执行器：``run()`` 是真正执行 pipeline 的唯一入口。

与 plombery 的核心差异：
- run 状态机为 PENDING → RUNNING → SUCCEEDED/FAILED/SKIPPED；
- UI 暂停通过 executor 级拦截实现（job 照常触发，但 run 标记为
  SKIPPED 并写日志），每次被拦截的触发都有迹可查；
- 整个任务循环支持 ``pipeline.timeout_seconds`` 超时，超时视为
  failed 并发出独立的 ``timeout`` 通知事件。
"""

import asyncio
import inspect
import json
import logging
import traceback
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Callable, Optional

from pydantic import BaseModel

from flowdeck.database import repository
from flowdeck.logger import close_run_loggers, get_logger
from flowdeck.notifications.engine import notification_manager
from flowdeck.pipeline.context import pipeline_context, run_context, task_context
from flowdeck.schemas import PipelineRunStatus
from flowdeck.storage import has_task_data, read_task_data, write_task_data

MANUAL_TRIGGER_ID = "_manual"

_logger = logging.getLogger(__name__)


class _TaskFailure(Exception):
    """任务循环内部用：携带失败 traceback 跳出循环。"""

    def __init__(self, error: str):
        super().__init__(error)
        self.error = error


@dataclass
class TaskFunctionSignature:
    has_positional_args: bool = False
    has_params_arg: bool = False


def check_task_signature(func: Callable) -> TaskFunctionSignature:
    """判断任务函数是否声明了位置参数（接收上游数据）与 ``params`` 参数。

    签名形如 ``def task_fn(previous_task_output, params: Model)``。
    严格按 ``parameter.kind`` 显式分支判定（plombery 原实现把类属性
    ``inspect.Parameter.VAR_POSITIONAL`` 当实例真值用，属恒真 bug，
    这里修正语义：位置参数收上游数据、名为 ``params`` 的参数收配置、
    ``**kwargs`` 收配置）。
    """
    result = TaskFunctionSignature()

    for name, parameter in inspect.signature(func).parameters.items():
        kind = parameter.kind
        if kind in (
            inspect.Parameter.POSITIONAL_ONLY,
            inspect.Parameter.POSITIONAL_OR_KEYWORD,
            inspect.Parameter.VAR_POSITIONAL,
        ):
            if name == "params":
                result.has_params_arg = True
            else:
                result.has_positional_args = True
        elif kind == inspect.Parameter.KEYWORD_ONLY and name == "params":
            result.has_params_arg = True
        elif kind == inspect.Parameter.VAR_KEYWORD:
            result.has_params_arg = True

    return result


async def _execute_task(task, flowing_data, params: Optional[BaseModel] = None):
    """调用单个 task.run：async 直接 await，sync 直接调。"""
    signature = check_task_signature(task.run)

    args = [flowing_data] if signature.has_positional_args else []
    kwargs = {"params": params} if params is not None and signature.has_params_arg else {}

    token = task_context.set(task)
    try:
        # async 直接 await；sync 直接调（iscoroutinefunction 会解包 functools.partial）
        if asyncio.iscoroutinefunction(task.run):
            return await task.run(*args, **kwargs)
        return task.run(*args, **kwargs)
    finally:
        task_context.reset(token)


def _store_task_output(run_id: int, task_id: str, result: Any, logger) -> None:
    """任务输出 JSON 落盘；不可序列化时 str() 兜底并注明。"""
    try:
        try:
            json.dumps(result, ensure_ascii=False)
            data = result
        except (TypeError, ValueError):
            data = {
                "_note": "task output is not JSON serializable, stored via str()",
                "value": str(result),
            }
        write_task_data(run_id, task_id, data)
    except Exception:
        logger.warning("Can't store the output of task %s", task_id, exc_info=True)


def _finish_task_run(task_run_id, task_start: datetime, status, error=None):
    duration = (datetime.now() - task_start).total_seconds()
    try:
        repository.update_task_run(
            task_run_id,
            status,
            end_time=datetime.now(),
            duration=duration,
            error=error,
        )
    except Exception:
        _logger.error("Failed to update task run %s", task_run_id, exc_info=True)


def _finish_run(pipeline_run, status, event: str, pipeline, trigger, error=None):
    """写终态（end_time/duration/error）并发出通知事件，返回最新 run。"""
    end_time = datetime.now()
    duration = (end_time - pipeline_run.start_time).total_seconds()
    try:
        run = repository.update_run_status(
            pipeline_run.id, status, end_time=end_time, duration=duration, error=error
        )
    except Exception:
        _logger.error("Failed to update run %s", pipeline_run.id, exc_info=True)
        run = None

    try:
        # fire-and-forget：emit 内部自行 spawn asyncio task，失败只记日志
        notification_manager.emit_run_event(event, run or pipeline_run, pipeline, trigger)
    except Exception:
        _logger.warning("Failed to emit %s event", event, exc_info=True)

    return run or pipeline_run


async def _run_all_tasks(
    pipeline,
    pipeline_run,
    pipeline_params,
    logger,
    resume_from: Optional[str] = None,
    source_run_id: Optional[int] = None,
):
    """顺序执行全部 tasks：上游输出流向下游，失败即中断。

    任务失败自动重试：``Task.retries`` 为额外重试次数（默认 0 不重试，
    按需配置），每次间隔 retry_delay 秒（固定间隔）；重试只对普通异常生效，
    超时取消（CancelledError）不重试直接中断。重试期间占用 pipeline
    整体 timeout_seconds 预算。

    断点续跑（``resume_from`` 指定起始 task id）：其前的任务不执行、记为
    SKIPPED，输入数据从 ``source_run_id`` 原始 run 的输出文件复用；上游
    产物文件已被清理时整个 run 失败（宁可失败也不带错数据继续跑）。
    """
    flowing_data = None

    if resume_from is not None and not any(t.id == resume_from for t in pipeline.tasks):
        raise _TaskFailure(
            f"cannot resume: task `{resume_from}` not found in pipeline `{pipeline.id}`"
        )

    resuming = resume_from is not None
    for task in pipeline.tasks:
        if resuming and task.id != resume_from:
            # 断点之前的任务：不执行，记 SKIPPED，并复用原 run 的输出供下游使用
            logger.info("Task %s skipped (resumed from %s)", task.id, resume_from)
            task_start = datetime.now()
            task_run = repository.create_task_run(
                pipeline_run.id, task.id, PipelineRunStatus.SKIPPED, task_start
            )
            _finish_task_run(task_run.id, task_start, PipelineRunStatus.SKIPPED)
            if source_run_id is not None:
                if not has_task_data(source_run_id, task.id):
                    raise _TaskFailure(
                        f"cannot resume: output of upstream task `{task.id}` in "
                        f"run #{source_run_id} is missing (cleaned up?)"
                    )
                flowing_data = read_task_data(source_run_id, task.id)
            continue

        resuming = False

        logger.info("Executing task %s", task.id)

        task_start = datetime.now()
        task_run = repository.create_task_run(
            pipeline_run.id, task.id, PipelineRunStatus.RUNNING, task_start
        )

        total_attempts = task.retries + 1
        for attempt in range(1, total_attempts + 1):
            try:
                result = await _execute_task(task, flowing_data, pipeline_params)
                break
            except asyncio.CancelledError:
                # 超时取消：当前 task 标记为失败后继续向上抛出（不重试）
                _finish_task_run(
                    task_run.id,
                    task_start,
                    PipelineRunStatus.FAILED,
                    error="task cancelled: pipeline timed out",
                )
                raise
            except Exception:
                if attempt >= total_attempts:
                    error = traceback.format_exc()
                    logger.error(
                        "Task %s failed after %d attempt(s)",
                        task.id,
                        attempt,
                        exc_info=True,
                    )
                    _finish_task_run(task_run.id, task_start, PipelineRunStatus.FAILED, error=error)
                    raise _TaskFailure(error)
                logger.warning(
                    "Task %s failed (attempt %d/%d), retrying in %ss",
                    task.id,
                    attempt,
                    total_attempts,
                    task.retry_delay,
                )
                if task.retry_delay > 0:
                    await asyncio.sleep(task.retry_delay)

        _store_task_output(pipeline_run.id, task.id, result, logger)
        _finish_task_run(task_run.id, task_start, PipelineRunStatus.SUCCEEDED)
        flowing_data = result


async def run(
    pipeline,
    trigger=None,
    params: Optional[dict] = None,
    pipeline_run=None,
    reason: str = "scheduled",
    resume_from: Optional[str] = None,
):
    """执行 pipeline 的全部 tasks（调度触发与手动触发共用入口）。

    - ``pipeline_run is None``：定时触发，先创建 PENDING run（reason="scheduled"）；
    - ``reason == "scheduled"`` 时执行 UI 暂停/触发器禁用拦截，命中则 run 标记
      SKIPPED 并写日志后返回；手动触发（reason="api"）不检查暂停状态；
    - 任务顺序执行，上游输出流向下游；任务配置 retries 时失败自动重试
      （默认 0 不重试），全部尝试耗尽 → 整个 run FAILED 并中断后续；
    - ``pipeline.timeout_seconds`` 有值时整个任务循环受 ``asyncio.wait_for`` 约束，
      超时 → run FAILED（error 注明 timeout）+ "timeout" 事件；
    - ``resume_from``：断点续跑起始 task id（其前任务 SKIPPED 并复用
      ``pipeline_run.source_run_id`` 原始 run 的任务输出）。
    """

    if pipeline_run is None:
        pipeline_run = repository.create_pipeline_run(
            pipeline_id=pipeline.id,
            trigger_id=trigger.id if trigger else MANUAL_TRIGGER_ID,
            status=PipelineRunStatus.PENDING,
            start_time=datetime.now(),
            reason=reason,
            input_params=None,
        )

    pipeline_token = None
    run_token = None
    logger = None

    try:
        if reason == "scheduled":
            # UI 暂停/触发器禁用拦截：job 照常触发，但 run 标记为 SKIPPED
            skip_reason = None
            if trigger and repository.is_trigger_disabled(pipeline.id, trigger.id):
                skip_reason = "trigger disabled by UI"
            elif repository.is_pipeline_paused(pipeline.id):
                override = repository.get_pipeline_override(pipeline.id)
                if override and override.resume_at and datetime.now() >= override.resume_at:
                    # 定时暂停到期：删除 override 自动恢复，本次照常执行
                    repository.clear_override(pipeline.id, "")
                    _logger.info(
                        "Pipeline %s pause expired at %s, auto-resumed",
                        pipeline.id,
                        override.resume_at,
                    )
                elif override and override.resume_at:
                    skip_reason = (
                        "pipeline paused by UI until "
                        f"{override.resume_at.strftime('%Y-%m-%d %H:%M')}"
                    )
                else:
                    skip_reason = "pipeline paused by UI"

            # 停机日历拦截：命中区间（全部或指定任务）→ 定时触发跳过并记录
            if not skip_reason:
                downtime = repository.find_downtime_exception(
                    pipeline.id, datetime.now().date()
                )
                if downtime:
                    skip_reason = f"downtime calendar: {downtime.reason or 'no reason'}"

            if skip_reason:
                pipeline_token = pipeline_context.set(pipeline)
                run_token = run_context.set(pipeline_run)
                logger = get_logger()

                pipeline_run = repository.update_run_status(
                    pipeline_run.id,
                    PipelineRunStatus.SKIPPED,
                    end_time=datetime.now(),
                    duration=(datetime.now() - pipeline_run.start_time).total_seconds(),
                    error=skip_reason,
                )
                logger.warning("run skipped: %s", skip_reason)
                return pipeline_run

        # 进入 RUNNING
        pipeline_run = repository.update_run_status(
            pipeline_run.id, PipelineRunStatus.RUNNING
        )
        pipeline_token = pipeline_context.set(pipeline)
        run_token = run_context.set(pipeline_run)
        logger = get_logger()

        logger.info(
            "Executing pipeline `%s` #%d via trigger `%s`",
            pipeline.id,
            pipeline_run.id,
            trigger.id if trigger else MANUAL_TRIGGER_ID,
        )

        # 解析 pipeline 参数：手动运行用传入 params，定时运行用默认值
        pipeline_params = None
        if pipeline.params:
            try:
                pipeline_params = pipeline.params(**(params or {}))
            except Exception:
                error = traceback.format_exc()
                logger.error("Invalid input params", exc_info=True)
                return _finish_run(
                    pipeline_run,
                    PipelineRunStatus.FAILED,
                    "failed",
                    pipeline,
                    trigger,
                    error=error,
                )
        elif params:
            logger.warning("This pipeline doesn't support input params")

        try:
            if pipeline.timeout_seconds and pipeline.timeout_seconds > 0:
                await asyncio.wait_for(
                    _run_all_tasks(
                        pipeline,
                        pipeline_run,
                        pipeline_params,
                        logger,
                        resume_from=resume_from,
                        source_run_id=pipeline_run.source_run_id,
                    ),
                    timeout=pipeline.timeout_seconds,
                )
            else:
                await _run_all_tasks(
                    pipeline,
                    pipeline_run,
                    pipeline_params,
                    logger,
                    resume_from=resume_from,
                    source_run_id=pipeline_run.source_run_id,
                )
        except asyncio.TimeoutError:
            logger.error("Pipeline timed out after %ss", pipeline.timeout_seconds)
            return _finish_run(
                pipeline_run,
                PipelineRunStatus.FAILED,
                "timeout",
                pipeline,
                trigger,
                error=f"pipeline timed out after {pipeline.timeout_seconds}s",
            )
        except _TaskFailure as exc:
            return _finish_run(
                pipeline_run,
                PipelineRunStatus.FAILED,
                "failed",
                pipeline,
                trigger,
                error=exc.error,
            )

        return _finish_run(
            pipeline_run, PipelineRunStatus.SUCCEEDED, "succeeded", pipeline, trigger
        )
    except Exception:
        # 最终兜底（xxl-job 语义：执行异常必须落终态）：拦截检查/状态更新等
        # 环节的意外异常若直接外抛，run 会永远停留在 PENDING/RUNNING
        _logger.error("Pipeline run crashed unexpectedly", exc_info=True)
        try:
            return repository.update_run_status(
                pipeline_run.id,
                PipelineRunStatus.FAILED,
                end_time=datetime.now(),
                duration=(datetime.now() - pipeline_run.start_time).total_seconds(),
                error=traceback.format_exc(),
            )
        except Exception:
            return pipeline_run
    finally:
        if pipeline_run is not None:
            # 关闭本次 run 的全部 logger（pipeline 级 + 各 task 级）的文件句柄
            close_run_loggers(pipeline_run.id)
        if run_token is not None:
            run_context.reset(run_token)
        if pipeline_token is not None:
            pipeline_context.reset(pipeline_token)
