"""调度核心：pipeline 注册、手动触发、暂停/禁用 override、系统级 job。

系统级 job（orchestrator.start() 时注册，异常全部吞掉只记日志）：
- ``__flowdeck_retention``：每日 01:00 清理超过 retention_days 的 runs 与文件产物；
- ``__flowdeck_missed_patrol``：每小时（minute=10）巡检漏跑，
  由 notifications.engine.run_missed_patrol 实现。

启动时执行崩溃恢复（recover_interrupted_runs）：把上次进程中断遗留的
PENDING/RUNNING run 标记为 FAILED，供重跑/断点续跑。
"""

import logging
from datetime import datetime, timedelta
from typing import Dict, List, Optional, Tuple

from apscheduler.executors.asyncio import AsyncIOExecutor
from apscheduler.job import Job
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger
from apscheduler.triggers.date import DateTrigger

from flowdeck.database import repository
from flowdeck.database.models import PipelineRun
from flowdeck.notifications.engine import run_missed_patrol
from flowdeck.pipeline._utils import get_job_id
from flowdeck.pipeline.pipeline import Pipeline
from flowdeck.pipeline.trigger import Trigger
from flowdeck.schemas import PipelineRunStatus
from flowdeck.storage import cleanup_files_before, delete_run_artifacts

from .executor import (
    MANUAL_TRIGGER_ID,
    cancel_run as _cancel_run,
    recover_interrupted_runs,
    run,
)

_logger = logging.getLogger(__name__)

RETENTION_JOB_ID = "__flowdeck_retention"
MISSED_PATROL_JOB_ID = "__flowdeck_missed_patrol"


def _retention_cleanup() -> None:
    """定时清理任务（每日 01:00）：run_retention_cleanup 的异常兜底包装。"""
    try:
        run_retention_cleanup()
    except Exception:
        _logger.error("Retention cleanup job failed", exc_info=True)


def run_retention_cleanup(days: int | None = None) -> Dict[str, int]:
    """执行一次保留期清理，返回统计（供定时任务与「立即清理」API 复用）。

    days=0 时全量清空（初始化）：删除全部 runs 与全部文件产物，不受保留
    策略开关影响；days=None 时按配置的 retention_days（<=0 跳过）；
    days>=1 时以该天数为准（设置页「删除 N 天前数据」）。
    先按 cutoff 删过期 runs（连文件产物），再按 mtime 兜底清扫孤儿文件
    （DB 已无对应 run 的日志/数据残留）。
    """
    retention_days = days if days is not None else repository.get_retention_days()
    result = {
        "retention_days": retention_days,
        "deleted_runs": 0,
        "deleted_files": 0,
    }
    if days != 0 and (not retention_days or retention_days <= 0):
        return result

    if days == 0:
        cutoff = datetime.now() + timedelta(seconds=1)
    else:
        cutoff = datetime.now() - timedelta(days=retention_days)
    run_ids = repository.delete_runs_before(cutoff)

    for run_id in run_ids:
        try:
            delete_run_artifacts(run_id)
        except Exception:
            _logger.warning("Can't delete artifacts of run %s", run_id, exc_info=True)

    result["deleted_runs"] = len(run_ids)

    try:
        # 孤儿文件兜底：DB 已无对应 run 的文件产物按 mtime 清扫
        result["deleted_files"] = cleanup_files_before(cutoff)
    except Exception:
        _logger.warning("Orphan file sweep failed", exc_info=True)

    if result["deleted_runs"] or result["deleted_files"]:
        _logger.info(
            "Retention cleanup removed %d runs / %d orphan files before %s",
            result["deleted_runs"],
            result["deleted_files"],
            cutoff,
        )
    return result


class _Orchestrator:
    def __init__(self) -> None:
        self.scheduler = AsyncIOScheduler()
        self._all_pipelines: Dict[str, Pipeline] = {}
        self._all_triggers: Dict[str, Tuple[Pipeline, Trigger]] = {}

    def _check_timezone(self) -> None:
        """时区防漂移自检：实际 UTC 偏移与期望不符时显式告警（防静默错位）。

        在 start()（init_db 之后）调用，期望值走 DB 优先（设置页可改）。
        """
        offset = datetime.now().astimezone().strftime("%z")
        expected = repository.get_expected_utc_offset().replace(":", "").strip()
        if expected and offset != expected:
            _logger.error(
                "Timezone mismatch: server UTC offset is %s but expected %s "
                "(settings expected_utc_offset). Scheduled fire times and stored "
                "naive datetimes will be misaligned until the OS timezone is fixed.",
                offset,
                expected,
            )

    def register_pipeline(self, pipeline: Pipeline) -> None:
        """注册 pipeline（幂等：重复 id print 后返回）。"""
        if pipeline.id in self._all_pipelines:
            print(f"Pipeline {pipeline.id} already registered")
            return

        self._all_pipelines[pipeline.id] = pipeline

        for trigger in pipeline.triggers:
            job_id = get_job_id(pipeline.id, trigger.id)
            self._all_triggers[job_id] = (pipeline, trigger)

            if trigger.paused:
                # 代码级暂停：完全不进调度器，但仍记入 _all_triggers（UI 可见）
                continue

            if self.scheduler.get_job(job_id):
                print(f"Job {job_id} already added")
                continue

            self.scheduler.add_job(
                id=job_id,
                name=job_id,
                func=run,
                trigger=trigger.schedule,
                kwargs=dict(pipeline=pipeline, trigger=trigger),
                # run once instead of many times if the scheduler determines that the
                # job should be run more than once in succession
                coalesce=True,
                # Jobs will be run even if they arrive 1 min late
                misfire_grace_time=60,
                max_instances=10_000,
            )

    def get_pipeline(self, pipeline_id: str) -> Optional[Pipeline]:
        """按 id 查找已注册 pipeline，未找到返回 None。"""
        return self._all_pipelines.get(pipeline_id)

    def unregister_pipeline(self, pipeline_id: str) -> bool:
        """注销 pipeline：移除调度器 job 与注册表（UI 任务改/删后重建用）。

        幂等：未注册时返回 False 不报错。
        """
        pipeline = self._all_pipelines.pop(pipeline_id, None)
        if pipeline is None:
            return False

        for trigger in pipeline.triggers:
            job_id = get_job_id(pipeline.id, trigger.id)
            self._all_triggers.pop(job_id, None)
            if self.scheduler.get_job(job_id):
                self.scheduler.remove_job(job_id)

        return True

    @property
    def pipelines(self) -> Dict[str, Pipeline]:
        return self._all_pipelines

    def get_pipeline_from_job_id(self, job_id: str) -> Pipeline:
        return self._all_triggers[job_id][0]

    def get_trigger_from_job_id(self, job_id: str) -> Trigger:
        return self._all_triggers[job_id][1]

    def get_job(self, pipeline_id: str, trigger_id: str) -> Optional[Job]:
        return self.scheduler.get_job(get_job_id(pipeline_id, trigger_id))

    # ------------------------------------------------------------------
    # 手动触发
    # ------------------------------------------------------------------

    def run_pipeline_now(
        self,
        pipeline: Pipeline,
        trigger: Optional[Trigger] = None,
        params: Optional[dict] = None,
        reason: str = "api",
        source_run_id: Optional[int] = None,
        resume_from: Optional[str] = None,
    ) -> PipelineRun:
        """立即手动触发一次运行（不检查 UI 暂停状态），返回 PENDING run。

        校验失败抛 ValueError（API 层转 422）。投递方式沿用 plombery：
        executor.submit_job + DateTrigger —— 走 APScheduler 执行通道，
        在 async 上下文与 sync 线程（如 FastAPI 线程池端点）里都能投递，
        且统一 job 执行/异常日志路径。要求 scheduler 已 start。

        - ``source_run_id``：重跑/断点续跑来源 run（记入 runs 表供追溯）；
        - ``resume_from``：断点续跑起始 task id（其前任务记 SKIPPED，
          输出数据从 source_run_id 的产物文件复用）。
        """
        if pipeline.params is not None and params:
            if not isinstance(params, dict):
                raise ValueError(
                    f"Invalid params for pipeline {pipeline.id}: "
                    f"expected dict, got {type(params).__name__}"
                )
            try:
                pipeline.params(**params)
            except Exception as exc:
                raise ValueError(
                    f"Invalid params for pipeline {pipeline.id}: {exc}"
                ) from exc

        trigger_id = trigger.id if trigger else MANUAL_TRIGGER_ID
        pipeline_run = repository.create_pipeline_run(
            pipeline_id=pipeline.id,
            trigger_id=trigger_id,
            status=PipelineRunStatus.PENDING,
            start_time=datetime.now(),
            reason=reason,
            input_params=params or None,
            source_run_id=source_run_id,
        )

        executor: AsyncIOExecutor = self.scheduler._lookup_executor("default")
        executor.submit_job(
            Job(
                self.scheduler,
                id=get_job_id(pipeline.id, trigger_id),
                func=run,
                args=[],
                kwargs={
                    "pipeline": pipeline,
                    "trigger": trigger,
                    "params": params,
                    "pipeline_run": pipeline_run,
                    "reason": reason,
                    "resume_from": resume_from,
                },
                max_instances=10_000,
                misfire_grace_time=None,
                trigger=DateTrigger(),
            ),
            [datetime.now()],
        )

        return pipeline_run

    # ------------------------------------------------------------------
    # 暂停 / 禁用（仅写 repository override，不操作调度器）
    # ------------------------------------------------------------------

    def pause_pipeline(
        self, pipeline_id: str, resume_at: Optional[datetime] = None
    ) -> None:
        repository.set_override(pipeline_id, "", resume_at=resume_at)

    def resume_pipeline(self, pipeline_id: str) -> None:
        repository.clear_override(pipeline_id, "")

    def disable_trigger(self, pipeline_id: str, trigger_id: str) -> None:
        repository.set_override(pipeline_id, trigger_id)

    def enable_trigger(self, pipeline_id: str, trigger_id: str) -> None:
        repository.clear_override(pipeline_id, trigger_id)

    # ------------------------------------------------------------------
    # 未来的运行时间
    # ------------------------------------------------------------------

    def get_next_run_times(
        self, pipeline_id: str, trigger_id: str, count: int = 5
    ) -> List[datetime]:
        """迭代 trigger.get_next_fire_time 计算 count 个未来触发时间。"""
        job = self.scheduler.get_job(get_job_id(pipeline_id, trigger_id))
        if job is None:
            return []

        fire_times: List[datetime] = []
        fire_time = None
        search_from = datetime.now().astimezone()

        for _ in range(count):
            fire_time = job.trigger.get_next_fire_time(fire_time, search_from)
            if fire_time is None:
                break
            fire_times.append(fire_time)
            search_from = fire_time

        return fire_times

    # ------------------------------------------------------------------
    # 运行管控：kill
    # ------------------------------------------------------------------

    def cancel_run(self, run_id: int) -> bool:
        """请求停止正在执行的 run（委托 executor 的 kill 实现）。"""
        return _cancel_run(run_id)

    # ------------------------------------------------------------------
    # 生命周期
    # ------------------------------------------------------------------

    def start(self) -> None:
        repository.init_db()
        try:
            recovered = recover_interrupted_runs()
            if recovered["runs"]:
                _logger.warning(
                    "Crash recovery: marked %d interrupted run(s) as failed "
                    "(%d task run(s))",
                    recovered["runs"],
                    recovered["task_runs"],
                )
        except Exception:
            _logger.error("Crash recovery failed", exc_info=True)
        self._check_timezone()
        self._register_system_jobs()
        self.scheduler.start()

    def stop(self) -> None:
        self.scheduler.shutdown(wait=False)

    def _register_system_jobs(self) -> None:
        if not self.scheduler.get_job(RETENTION_JOB_ID):
            self.scheduler.add_job(
                id=RETENTION_JOB_ID,
                name=RETENTION_JOB_ID,
                func=_retention_cleanup,
                trigger=CronTrigger(hour=1, minute=0),
                coalesce=True,
                misfire_grace_time=3600,
                max_instances=1,
            )

        if not self.scheduler.get_job(MISSED_PATROL_JOB_ID):
            self.scheduler.add_job(
                id=MISSED_PATROL_JOB_ID,
                name=MISSED_PATROL_JOB_ID,
                func=run_missed_patrol,
                trigger=CronTrigger(minute=10),
                coalesce=True,
                misfire_grace_time=600,
                max_instances=1,
            )


orchestrator = _Orchestrator()


def run_pipeline_now(
    pipeline: Pipeline,
    trigger: Optional[Trigger] = None,
    params: Optional[dict] = None,
    reason: str = "api",
    source_run_id: Optional[int] = None,
    resume_from: Optional[str] = None,
) -> PipelineRun:
    """模块级便捷封装（plombery 兼容），委托给 orchestrator 单例。"""
    return orchestrator.run_pipeline_now(
        pipeline, trigger, params, reason, source_run_id, resume_from
    )


def cancel_run(run_id: int) -> bool:
    """模块级便捷封装：请求停止正在执行的 run，委托给 orchestrator 单例。"""
    return orchestrator.cancel_run(run_id)
