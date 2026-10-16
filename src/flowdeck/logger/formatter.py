"""JSON 日志格式化器。

与 plombery 的核心差异（根修其 UTC 缺陷）：时间戳使用本地时间 +
本地时区偏移（如 ``2026-10-15T12:00:00.123+08:00``），
而非 plombery 的 UTC ``Z`` 后缀。
"""

import json
import logging
from datetime import datetime
from time import localtime
from typing import Any, Dict, Optional


DEFAULT_LOG_ATTRIBUTES = {
    "level": "levelname",
    "message": "message",
    "loggerName": "name",
    "timestamp": "asctime",
}


def _local_timezone_offset() -> str:
    """本地时区偏移，格式 ±HH:MM（如 +08:00）。"""
    offset = datetime.now().astimezone().strftime("%z")  # 如 +0800
    if len(offset) >= 5:
        return f"{offset[:3]}:{offset[3:]}"
    return "+00:00"


class JsonFormatter(logging.Formatter):
    """输出 JSON 行日志。

    @param pipeline: pipeline id（None 时从 LogRecord 的 extra 读取）
    @param task: task id（None 时从 LogRecord 的 extra 读取）
    @param fmt_dict: Key: logging 格式属性 pairs
    @param time_format: time.strftime() 格式串，默认 "%Y-%m-%dT%H:%M:%S"
    @param msec_format: 毫秒后缀格式串，默认为 ".%03d{本地时区偏移}"
    """

    def __init__(
        self,
        pipeline: Optional[str] = None,
        task: Optional[str] = None,
        fmt_dict: Optional[Dict[str, str]] = None,
        time_format: str = "%Y-%m-%dT%H:%M:%S",
        msec_format: Optional[str] = None,
    ):
        self.pipeline = pipeline
        self.task = task
        self.fmt_dict = fmt_dict if fmt_dict is not None else DEFAULT_LOG_ATTRIBUTES
        self.default_time_format = time_format
        # 毫秒后缀使用本地时区偏移（如 .123+08:00），而非 UTC 的 Z
        self.default_msec_format = (
            msec_format
            if msec_format is not None
            else f"%s.%03d{_local_timezone_offset()}"
        )
        self.datefmt = None
        # 使用本地时间（plombery 用 gmtime 存 UTC）
        self.converter = localtime

    def usesTime(self) -> bool:
        """Overwritten to look for the attribute in the format dict values
        instead of the fmt string.
        """
        return "asctime" in self.fmt_dict.values()

    def formatMessage(self, record) -> Dict[str, Any]:
        """Overwritten to return a dictionary of the relevant LogRecord attributes
        instead of a string.
        """
        msg = {
            fmt_key: record.__dict__[fmt_val]
            for fmt_key, fmt_val in self.fmt_dict.items()
        }
        msg["pipeline"] = (
            self.pipeline
            if self.pipeline is not None
            else getattr(record, "pipeline", None)
        )
        msg["task"] = (
            self.task if self.task is not None else getattr(record, "task", None)
        )
        msg["run_id"] = getattr(record, "run_id", None)

        return msg

    def format(self, record) -> str:
        """Mostly the same as the parent's class method, the difference being
        that a dict is manipulated and dumped as JSON instead of a string.
        """
        record.message = record.getMessage()

        if self.usesTime():
            record.asctime = self.formatTime(record, self.datefmt)

        message_dict = self.formatMessage(record)

        if record.exc_info:
            # Cache the traceback text to avoid converting it multiple times
            # (it's constant anyway)
            if not record.exc_text:
                record.exc_text = self.formatException(record.exc_info)

        if record.exc_text:
            message_dict["exc_info"] = record.exc_text

        if record.stack_info:
            message_dict["stack_info"] = self.formatStack(record.stack_info)

        return json.dumps(message_dict, default=str, ensure_ascii=False)
