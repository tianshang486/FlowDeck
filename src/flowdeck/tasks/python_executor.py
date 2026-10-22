"""Python 单文件脚本任务执行器（UI 任务使用）。

脚本语义：把一段 Python 脚本贴进平台直接跑，脚本里可用 ``${变量}``
占位符（执行前渲染，与 SQL/HTTP 任务同一套动态参数语义）。执行时注入
``params``（最终变量表 dict）、``logger``、``json`` / ``datetime`` / ``re``；
脚本把结果赋给 ``result`` 变量即作为任务输出落盘（未赋值不算失败）。

**安全边界（如实声明，不做假承诺）**：没有沙箱。能贴脚本的人 = 能读写本机
文件/网络/环境变量，任务配置页因此是「高权限入口」，生产环境务必靠平台
认证 + 内网部署保护；``timeout_seconds`` 对已进入 C 扩展或死循环的线程
杀不掉，只会把 run 记为 FAILED（与现有 SQL 阻塞路径同一限制）。
"""

import concurrent.futures
import datetime as _datetime
import json
import re
import time
import traceback
from typing import Any, Dict, List, Optional, Sequence

from flowdeck.logger import get_logger
from flowdeck.tasks.timevars import render_vars

TEST_TIMEOUT_SECONDS = 10
"""「测试脚本」端点的早退上限（超时返回 ok=false；线程杀不掉，见模块说明）"""


def script_filename(task_id: str) -> str:
    """脚本在 traceback 里的虚拟文件名（用于裁剪/回溯定位）。"""
    return f"<ui-task:{task_id}>"


def _line_preview(script: str, lineno: int) -> Optional[str]:
    lines = (script or "").splitlines()
    if 1 <= lineno <= len(lines):
        return lines[lineno - 1].strip()
    return None


def format_script_error(exc: BaseException, script: str, task_id: str) -> str:
    """把脚本异常压成「第 N 行: 类型: 消息（+该行原文）」。

    只保留脚本自身的栈帧（剥掉 ``exec`` 与执行器/框架栈帧），因此错误
    信息指向脚本真实行号，而不是框架内部代码。
    """
    filename = script_filename(task_id)

    if isinstance(exc, SyntaxError):
        lineno = exc.lineno or 0
        message = exc.msg or "语法错误"
        text = (exc.text or _line_preview(script, lineno) or "").strip()
        result = f"第 {lineno} 行: {message}"
        return f"{result}\n    {text}" if text else result

    frames = [
        frame
        for frame in traceback.extract_tb(exc.__traceback__)
        if frame.filename == filename
    ]
    if not frames:
        return f"{type(exc).__name__}: {exc}"

    innermost = frames[-1]
    text = innermost.line or _line_preview(script, innermost.lineno or 0)
    message = f"第 {innermost.lineno} 行: {type(exc).__name__}: {exc}"
    return f"{message}\n    {text.strip()}" if text else message


def check_script(script: str, task_id: str = "ui-task") -> None:
    """语法预检（保存时即拦成 422）；不通过抛 ValueError（含行号与原文）。"""
    if not (script or "").strip():
        raise ValueError("Python 脚本不能为空")
    try:
        compile(script, script_filename(task_id), "exec")
    except SyntaxError as exc:
        raise ValueError(f"Python 脚本语法错误，{format_script_error(exc, script, task_id)}") from exc


class ScriptLogger:
    """注入脚本的 ``logger``：既写 run 日志，也缓存到回显缓冲区。

    「测试脚本」端点把缓冲区回显给界面；正式运行时与框架日志同链路。
    """

    def __init__(self, delegate: Optional[Any] = None):
        self._delegate = delegate or get_logger()
        self.lines: List[str] = []

    def _log(self, level: str, message: str) -> None:
        text = str(message)
        self.lines.append(f"{level.upper()} {text}")
        getattr(self._delegate, level, self._delegate.info)(text)

    def info(self, message: Any) -> None:
        self._log("info", message)

    def warning(self, message: Any) -> None:
        self._log("warning", message)

    def error(self, message: Any) -> None:
        self._log("error", message)

    def debug(self, message: Any) -> None:
        self._log("debug", message)


def _build_namespace(
    task_id: str, params: Dict[str, str], logger: ScriptLogger
) -> Dict[str, Any]:
    return {
        "__name__": f"ui_task_{task_id}",
        "params": dict(params),
        "logger": logger,
        "json": json,
        "datetime": _datetime,
        "re": re,
    }


def _execute(
    rendered: str,
    task_id: str,
    params: Dict[str, str],
    logger: ScriptLogger,
) -> Any:
    """编译并执行**渲染后**的脚本，返回脚本设置的 ``result`` 变量值。"""
    namespace = _build_namespace(task_id, params, logger)
    code = compile(rendered, script_filename(task_id), "exec")
    exec(code, namespace)  # noqa: S102 —— 任务配置页本身就是高权限入口
    return namespace.get("result")


def execute_python_task(
    script: str,
    values: Dict[str, str],
    task_id: str = "ui-task",
    var_names: Optional[Sequence[str]] = None,
) -> Dict[str, Any]:
    """执行一次 Python 脚本任务（同步阻塞，调用方负责放线程池）。

    先渲染 ``${变量}`` 再编译执行（渲染会改变脚本文本，故编译必须发生在
    渲染之后；``check_script`` 的保存期预检只做语法把关）。

    返回 ``{"result": ..., "note": ..., "logs": [...]}``；脚本抛异常时
    被裁剪为「第 N 行: 类型: 消息（+行原文）」后重新抛出（复用现有
    run FAILED + 通知链）。
    """
    rendered = render_vars(script, values, var_names)
    logger = ScriptLogger()
    try:
        result = _execute(rendered, task_id, values, logger)
    except Exception as exc:
        message = format_script_error(exc, rendered, task_id)
        logger.error(message)
        raise RuntimeError(message) from exc

    output: Dict[str, Any] = {"result": result, "logs": logger.lines}
    if result is None:
        output["note"] = "脚本未设置 result 变量"
    return output


def test_python_script(
    script: str,
    values: Dict[str, str],
    task_id: str = "ui-task",
    var_names: Optional[Sequence[str]] = None,
    timeout: float = TEST_TIMEOUT_SECONDS,
) -> Dict[str, Any]:
    """测试脚本：线程池里跑一次，带着回显日志；失败也返回结果。

    返回 ``{"ok", "elapsed_ms", "error", "result", "logs", "rendered_script"}``：
    ``rendered_script`` 是实际执行的文本，便于界面核对变量渲染结果。
    超时只能让端点先返回（``ok=false``）——线程本身杀不掉，见模块说明。
    """
    start = time.monotonic()

    def _elapsed() -> int:
        return round((time.monotonic() - start) * 1000)

    try:
        rendered = render_vars(script, values, var_names)
    except ValueError as exc:
        return {
            "ok": False,
            "elapsed_ms": _elapsed(),
            "error": str(exc),
            "result": None,
            "logs": [],
            "rendered_script": None,
        }

    logger = ScriptLogger()
    pool = concurrent.futures.ThreadPoolExecutor(max_workers=1)
    try:
        result = pool.submit(_execute, rendered, task_id, values, logger).result(
            timeout=timeout
        )
    except concurrent.futures.TimeoutError:
        return {
            "ok": False,
            "elapsed_ms": _elapsed(),
            "error": (
                f"脚本执行超过 {timeout:g} 秒未结束（测试已中断等待，"
                "但该线程仍在后台运行；请检查死循环或阻塞调用）"
            ),
            "result": None,
            "logs": logger.lines,
            "rendered_script": rendered,
        }
    except Exception as exc:
        return {
            "ok": False,
            "elapsed_ms": _elapsed(),
            "error": format_script_error(exc, rendered, task_id),
            "result": None,
            "logs": logger.lines,
            "rendered_script": rendered,
        }
    finally:
        # wait=False：超时后立即返回（否则 __exit__ 的 shutdown(wait=True)
        # 会一直等到脚本线程结束，「早退」就形同虚设）；线程本身杀不掉，
        # 只能放弃等待，见模块说明。
        pool.shutdown(wait=False)

    return {
        "ok": True,
        "elapsed_ms": _elapsed(),
        "error": None,
        "result": result,
        "logs": logger.lines,
        "rendered_script": rendered,
    }