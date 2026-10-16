"""运行日志：get_logger 从 contextvars 取 pipeline/task/run，写 JSONL 文件并广播。"""

import logging
from typing import Optional

from flowdeck.logger.formatter import JsonFormatter
from flowdeck.logger.web_socket_handler import broadcast_handler
from flowdeck.pipeline.context import pipeline_context, run_context, task_context
from flowdeck.storage import get_logs_filename


def get_logger() -> logging.LoggerAdapter:
    """获取当前 task / pipeline 的 logger。

    必须在任务函数内或运行 pipeline 的内部函数中调用（依赖 contextvars）。
    当 run / pipeline 上下文未设置（手动场景）时，退化为普通控制台
    LoggerAdapter，不会崩溃。
    """
    pipeline = pipeline_context.get(None)
    task = task_context.get(None)
    pipeline_run = run_context.get(None)

    if pipeline_run is None or pipeline is None:
        return _get_fallback_logger(pipeline, task)

    json_formatter = JsonFormatter(pipeline=pipeline.id, task=task.id if task else None)

    # 每个 pipeline run（+task）一个唯一命名的 logger，
    # 避免后续 run 复用同一 logger 导致日志文件句柄不更新
    # （plombery issue #131 的同类处理）
    logger_name = f"flowdeck.{pipeline_run.id}"

    # pipeline 与 task 各自独立命名，不能是父子关系，否则会产生双份日志
    if task:
        logger_name += f"-{task.id}"

    logger = logging.getLogger(logger_name)
    logger.setLevel(logging.DEBUG)

    # getLogger 会返回之前创建的同名 logger，避免重复挂载相同 handler
    if not logger.handlers:
        # encoding 必须显式 utf-8：Windows 默认 locale 编码（GBK）会把中文
        # 日志写成 GBK 字节，API 端按 utf-8 读取即抛 UnicodeDecodeError（500）
        json_handler = logging.FileHandler(
            get_logs_filename(pipeline_run.id), encoding="utf-8"
        )
        json_handler.setFormatter(json_formatter)
        logger.addHandler(json_handler)
        logger.addHandler(broadcast_handler)

    # 共享的广播 handler 使用无上下文的 formatter：
    # pipeline/task/run_id 一律从 LogRecord（LoggerAdapter 的 extra）读取，
    # 避免并发 run 之间互相覆盖 formatter
    if broadcast_handler.formatter is None:
        broadcast_handler.setFormatter(JsonFormatter())

    extra_log_info = {
        "pipeline": pipeline.id,
        "run_id": pipeline_run.id,
        "task": task.id if task else None,
    }

    return logging.LoggerAdapter(logger, extra_log_info)


def _get_fallback_logger(pipeline, task) -> logging.LoggerAdapter:
    """无 run 上下文时的退化实现：普通控制台输出。"""
    name = "flowdeck.manual"
    if pipeline:
        name += f".{pipeline.id}"
    if task:
        name += f".{task.id}"

    logger = logging.getLogger(name)
    logger.setLevel(logging.INFO)
    logger.propagate = False

    if not logger.handlers:
        logger.addHandler(logging.StreamHandler())

    return logging.LoggerAdapter(
        logger,
        {
            "pipeline": pipeline.id if pipeline else None,
            "run_id": None,
            "task": task.id if task else None,
        },
    )


def close_logger(logger: logging.LoggerAdapter) -> None:
    """关闭 logger 持有的资源与文件句柄（plombery issue #491 的同类处理）。

    共享的 broadcast_handler 只从当前 logger 移除、不关闭，
    以便后续 run 继续使用。
    """
    for handler in list(logger.logger.handlers):
        logger.logger.removeHandler(handler)
        if handler is not broadcast_handler:
            handler.close()


def close_run_loggers(run_id: int) -> None:
    """关闭本次 run 产生的全部 logger 的 handler（pipeline 级 + 各 task 级）。

    任务函数内调用 ``get_logger()`` 会按 ``flowdeck.{run_id}-{task_id}``
    再建独立 logger（各自持有 FileHandler），这些 handler 无人引用，
    必须按命名约定统一回收——否则每次 run 每个任务泄漏一个文件句柄，
    Windows 下还会导致日志文件无法删除。
    """
    rid = str(run_id)
    for name, item in list(logging.Logger.manager.loggerDict.items()):
        if not isinstance(item, logging.Logger):
            continue
        if not name.startswith("flowdeck."):
            continue
        rest = name[len("flowdeck."):]
        if rest != rid and not rest.startswith(rid + "-"):
            continue
        for handler in list(item.handlers):
            item.removeHandler(handler)
            if handler is not broadcast_handler:
                handler.close()
