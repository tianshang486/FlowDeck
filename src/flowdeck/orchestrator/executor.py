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
from typing import Any, Callable, Dict, Optional, Set

from pydantic import BaseModel

from flowdeck.database import repository
from flowdeck.logger import close_run_loggers, get_logger
from flowdeck.notifications.engine import notification_manager
from flowdeck.pipeline.context import pipeline_context, run_context, task_context
from flowdeck.schemas import PipelineRunStatus
from flowdeck.storage import has_task_data, read_task_data, write_task_data

MANUAL_TRIGGER_ID = "_manual"

_logger = logging.getLogger(__name__)

# 正在执行的 run：run_id -> asyncio.Task（kill API 用，进程内有效）
_active_runs: Dict[int, asyncio.Task] = {}
# 被 kill API 主动取消的 run id（区分「用户 kill」与「超时取消」两种 CancelledError）
_killed_run_ids: Set[int] = set()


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


def _notify_task_result(pipeline_run, task, result, task_start: datetime) -> None:
    """任务成功后按任务配置把结果直发企微（未配置 / YAML 任务为空操作）。

    补数 run 会逐日执行，避免一次回填刷屏，补数期间不发结果通知。
    """
    if getattr(pipeline_run, "reason", None) == "backfill":
        return
    try:
        # 延迟 import：保持 executor 与本模块无环，与 notifications.engine 约定一致
        from flowdeck.notifications.task_result import notify_task_result

        notify_task_result(
            pipeline_run.pipeline_id,
            task.id,
            result,
            task_start,
            pipeline_run.id,
        )
    except Exception:
        _logger.warning("Failed to notify task result for %s", task.id, exc_info=True)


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

    任务级超时（``Task.timeout_seconds``，None 不限制）：单个任务超过时限
    按失败处理，错误消息注明超时；与普通失败一样参与重试。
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
                if task.timeout_seconds and task.timeout_seconds > 0:
                    # 任务级超时：wait_for 超时后取消内部协程并抛 TimeoutError
                    result = await asyncio.wait_for(
                        _execute_task(task, flowing_data, pipeline_params),
                        timeout=task.timeout_seconds,
                    )
                else:
                    result = await _execute_task(task, flowing_data, pipeline_params)
                break
            except asyncio.CancelledError:
                # 取消（用户 kill 或超时）：当前 task 标记为失败后继续向上抛出（不重试）
                _finish_task_run(
                    task_run.id,
                    task_start,
                    PipelineRunStatus.FAILED,
                    error=(
                        "task cancelled by user (kill)"
                        if pipeline_run.id in _killed_run_ids
                        else "task cancelled: pipeline timed out"
                    ),
                )
                raise
            except asyncio.TimeoutError:
                # 任务级超时（wait_for 抛出）按「超时失败」处理（可重试）；
                # 任务未配置 timeout_seconds 时，这里是任务内部抛出的原生
                # TimeoutError（3.11+ 中 socket.timeout 即其别名），须按普通
                # 异常处理，避免误标超时并保留真实 traceback。
                timed_out = bool(task.timeout_seconds and task.timeout_seconds > 0)
                if timed_out:
                    error = (
                        f"task `{task.id}` timed out after {task.timeout_seconds}s"
                    )
                    logger.error("Task %s timed out after %ss", task.id, task.timeout_seconds)
                else:
                    error = traceback.format_exc()
                    logger.error(
                        "Task %s failed after %d attempt(s)",
                        task.id,
                        attempt,
                        exc_info=True,
                    )
                if attempt >= total_attempts:
                    _finish_task_run(task_run.id, task_start, PipelineRunStatus.FAILED, error=error)
                    if timed_out:
                        raise _TaskFailure(error) from None
                    raise _TaskFailure(error)
                logger.warning(
                    "Task %s %s (attempt %d/%d), retrying in %ss",
                    task.id,
                    "timed out" if timed_out else "failed",
                    attempt,
                    total_attempts,
                    task.retry_delay,
                )
                if task.retry_delay > 0:
                    await asyncio.sleep(task.retry_delay)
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
        # 图片渲染是纯 CPU 的重活，放线程池里跑，避免阻塞事件循环上的调度与接口响应
        await asyncio.to_thread(
            _notify_task_result, pipeline_run, task, result, task_start
        )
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
      ``pipeline_run.source_run_id`` 原始 run 的任务输出）；
    - 并发策略 ``pipeline.concurrency``（默认 skip）：同 pipeline 已有
      运行中 run 时，skip 放弃本次（SKIPPED 留痕），cancel_previous
      先 kill 旧 run 再执行，parallel 完全并行。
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
                # 跳过也发通知事件（error 字段携带跳过原因），匹配规则自行决定是否接收
                try:
                    notification_manager.emit_run_event(
                        "skipped", pipeline_run, pipeline, trigger
                    )
                except Exception:
                    _logger.warning("Failed to emit skipped event", exc_info=True)
                return pipeline_run

        # 并发互斥：同 pipeline 已有运行中 run 时的策略（对所有触发方式生效）。
        # 默认 skip：重叠触发直接放弃本次并留痕，防止重复写库/重复调用；
        # cancel_previous：kill 在跑的旧 run（取消在最近 await 点生效）再执行。
        concurrency = (getattr(pipeline, "concurrency", None) or "skip").lower()
        if concurrency != "parallel":
            running_ids = repository.list_running_run_ids(
                pipeline.id, exclude_run_id=pipeline_run.id
            )
            if running_ids:
                if concurrency == "cancel_previous":
                    for running_id in running_ids:
                        _logger.info(
                            "concurrency=cancel_previous: killing run %d of pipeline %s",
                            running_id,
                            pipeline.id,
                        )
                        cancel_run(running_id)
                else:
                    pipeline_token = pipeline_context.set(pipeline)
                    run_token = run_context.set(pipeline_run)
                    logger = get_logger()

                    skip_reason = (
                        f"concurrency=skip: run #{running_ids[-1]} of this "
                        "pipeline is still running"
                    )
                    pipeline_run = repository.update_run_status(
                        pipeline_run.id,
                        PipelineRunStatus.SKIPPED,
                        end_time=datetime.now(),
                        duration=(datetime.now() - pipeline_run.start_time).total_seconds(),
                        error=skip_reason,
                    )
                    logger.warning("run skipped: %s", skip_reason)
                    # 并发放弃同样发 skipped 事件（error 携带在跑的 run 编号）
                    try:
                        notification_manager.emit_run_event(
                            "skipped", pipeline_run, pipeline, trigger
                        )
                    except Exception:
                        _logger.warning("Failed to emit skipped event", exc_info=True)
                    return pipeline_run

        # 进入 RUNNING
        pipeline_run = repository.update_run_status(
            pipeline_run.id, PipelineRunStatus.RUNNING
        )
        pipeline_token = pipeline_context.set(pipeline)
        run_token = run_context.set(pipeline_run)
        logger = get_logger()

        # 注册进活动表（kill API 按 run_id 定位 asyncio.Task 取消）
        current_task = asyncio.current_task()
        if current_task is not None:
            _active_runs[pipeline_run.id] = current_task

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
        except asyncio.CancelledError:
            # 用户 kill：落终态（error 注明），后续可用断点续跑恢复；
            # 非 kill 的取消（如进程退出）不落终态，交给启动时崩溃恢复
            if pipeline_run.id in _killed_run_ids:
                logger.warning(
                    "Pipeline run %d cancelled by user (kill)", pipeline_run.id
                )
                return _finish_run(
                    pipeline_run,
                    PipelineRunStatus.FAILED,
                    "failed",
                    pipeline,
                    trigger,
                    error="run cancelled by user (kill)",
                )
            logger.warning(
                "Pipeline run %d cancelled without kill request"
                " (treated as process interruption)",
                pipeline_run.id,
            )
            raise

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
            _active_runs.pop(pipeline_run.id, None)
            # 无论以何种方式结束（含任务代码吞掉 CancelledError 的边缘场景）
            # 都清理 kill 标记，避免残留条目影响诊断
            _killed_run_ids.discard(pipeline_run.id)
        if run_token is not None:
            run_context.reset(run_token)
        if pipeline_token is not None:
            pipeline_context.reset(pipeline_token)


# ---------------------------------------------------------------------------
# 运行管控：kill / 崩溃恢复
# ---------------------------------------------------------------------------


def is_run_active(run_id: int) -> bool:
    """run 是否正在本进程内执行（有注册的 asyncio.Task）。"""
    return run_id in _active_runs


def cancel_run(run_id: int) -> bool:
    """请求取消正在执行的 run（kill）：向其 asyncio.Task 投递 CancelledError。

    取消在最近的 await 点生效；同步阻塞型任务（不 await 的普通函数）
    无法被打断，会在其结束后才终止。返回 False 表示该 run 不在当前
    进程的执行队列中（未运行/僵尸状态）。
    """
    task = _active_runs.get(run_id)
    if task is None or task.done():
        return False

    _killed_run_ids.add(run_id)
    task.cancel()
    _logger.warning("Kill requested for run %d", run_id)
    return True


def recover_interrupted_runs() -> Dict[str, int]:
    """崩溃恢复：启动时清理上次进程中断遗留的 PENDING/RUNNING run。

    进程中断（断电/kill 进程/崩溃）时 run 停留在 RUNNING（或尚未开始
    执行的 PENDING），没有任何执行路径再处理它们。这里统一标记为
    FAILED（error 注明进程中断），RUNNING 的 task_runs 一并落失败；
    之后用户可走常规的重跑/断点续跑入口恢复。返回统计：
    {"runs": 清理的 run 数, "task_runs": 连带失败的 task_run 数}。
    """
    now = datetime.now()
    stats = {"runs": 0, "task_runs": 0}

    interrupted = repository.list_runs_by_statuses(
        [PipelineRunStatus.RUNNING, PipelineRunStatus.PENDING]
    )
    for run_row in interrupted:
        if run_row.status == PipelineRunStatus.RUNNING.value:
            error = (
                "进程中断：服务重启时该运行仍在执行中"
                "（崩溃恢复自动标记为失败，可用重跑/断点续跑恢复）"
            )
        else:
            error = (
                "进程中断：服务重启时该运行尚未开始执行"
                "（崩溃恢复自动标记为失败，可重跑）"
            )
        try:
            stats["task_runs"] += repository.fail_running_task_runs(run_row.id, error)
            repository.update_run_status(
                run_row.id,
                PipelineRunStatus.FAILED,
                end_time=now,
                duration=(now - run_row.start_time).total_seconds(),
                error=error,
            )
            close_run_loggers(run_row.id)
            stats["runs"] += 1
            _logger.warning(
                "Recovered interrupted run %d (was %s, pipeline=%s)",
                run_row.id,
                run_row.status,
                run_row.pipeline_id,
            )
        except Exception:
            _logger.error(
                "Failed to recover interrupted run %d", run_row.id, exc_info=True
            )
    return stats
