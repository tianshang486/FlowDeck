"""SQL / 存储过程执行器（UI 任务使用）。

执行逻辑与 TotalScheduled 的 sql_scheduler 保持一致（成熟路径复用）：
- 存储过程：构建 ``EXEC @result = ...`` 脚本，显式 ``SET XACT_ABORT ON``
  保证出错回滚，收集结果集（每个最多保留 20 行防大结果集撑爆内存），
  最后一个结果集为脚本生成的返回值；
- SQL 脚本：直接执行不收集结果集（SELECT 型脚本可能返回海量行，只取 rowcount）；
- ``${data_date}`` 等时间变量在执行时渲染（见 timevars），补数时可用
  overrides 覆盖为历史日期。
"""

import logging
from typing import Any, Dict, List, Optional

from flowdeck.tasks.timevars import build_time_vars, render_vars

PROC_OUTPUT_ROW_LIMIT = 20
"""存储过程输出每个结果集最多保留的行数（定时过程应只返回汇总信息）"""

_logger = logging.getLogger(__name__)


def _json_safe(value: Any) -> Any:
    """保持可 JSON 序列化的类型不变（date/Decimal 等转字符串）。"""
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    return str(value)


def _format_sql_literal(value: Any) -> str:
    """将参数值格式化为 SQL 字面量（值来自任务定义者自己，视为可信输入）。"""
    if value is None:
        return "NULL"
    if isinstance(value, bool):
        return "1" if value else "0"
    if isinstance(value, (int, float)):
        return str(value)
    return "N'" + str(value).replace("'", "''") + "'"


def build_procedure_script(procedure: str, params: Optional[Dict[str, Any]]) -> str:
    """构建存储过程执行脚本：传入参数、捕获返回值并带回。"""
    args = ", ".join(
        f"@{name} = {_format_sql_literal(value)}"
        for name, value in (params or {}).items()
    )
    arg_str = (" " + args) if args else ""
    return "\n".join(
        [
            "SET NOCOUNT ON;",
            "SET XACT_ABORT ON;",
            "DECLARE @result int;",
            f"EXEC @result = {procedure}{arg_str};",
            "SELECT @result AS result;",
        ]
    )


def render_task_sql(
    task_type: str,
    sql_text: str,
    params: Optional[Dict[str, Any]] = None,
    var_overrides: Optional[Dict[str, str]] = None,
    now: Optional[Any] = None,
):
    """渲染时间变量，返回 ``(最终SQL脚本, 存储过程参数)``。

    - sql 类型：渲染 SQL 脚本文本；
    - procedure 类型：存储过程名不渲染，字符串型参数值渲染（如
      ``{"数据日期": "${data_date}"}``）。
    var_overrides 用于补数/手动运行覆盖变量（如 data_date=2026-10-01）。
    """
    values = build_time_vars(var_overrides, now=now)

    if task_type == "procedure":
        rendered_params = {
            name: (
                render_vars(value, values) if isinstance(value, str) else value
            )
            for name, value in (params or {}).items()
        }
        return build_procedure_script(sql_text, rendered_params), rendered_params

    return render_vars(sql_text, values), None


def execute_sql_task(
    conn_str: str,
    task_type: str,
    sql_text: str,
    params: Optional[Dict[str, Any]] = None,
    var_overrides: Optional[Dict[str, str]] = None,
) -> Dict[str, Any]:
    """执行一次 SQL / 存储过程任务（同步阻塞，调用方负责放线程池）。

    返回 ``{"script": 渲染后脚本, "rowcount": ..., "result": 返回值,
    "procedure_output": [...]}``；连接或执行失败时抛异常（由任务框架
    记录并决定重试/失败）。
    """
    try:
        import pyodbc
    except ImportError as exc:  # 未安装 pyodbc 时给出可操作的提示
        raise RuntimeError(
            "UI SQL 任务需要 pyodbc 驱动库：pip install pyodbc，"
            "并确保目标数据库的 ODBC Driver 已安装"
        ) from exc

    script, _ = render_task_sql(task_type, sql_text, params, var_overrides)

    conn = None
    try:
        conn = pyodbc.connect(conn_str, timeout=30)
        cursor = conn.cursor()
        try:
            cursor.execute(script)

            # 仅存储过程任务收集结果集（过程自身的 SELECT 输出 + 脚本末尾的 SELECT @result）
            # SQL 脚本任务不收集：SELECT 型 SQL 可能返回海量行，只取 rowcount，不把数据拉进内存
            result_sets: List[Dict[str, Any]] = []
            if task_type == "procedure":
                while True:
                    if cursor.description is not None:
                        columns = [d[0] for d in cursor.description]
                        # 每个结果集最多保留前 N 行，防止过程内大 SELECT 撑爆内存
                        rows = [
                            [_json_safe(v) for v in row]
                            for row in cursor.fetchmany(PROC_OUTPUT_ROW_LIMIT)
                        ]
                        result_sets.append({"columns": columns, "rows": rows})
                    if not cursor.nextset():
                        break

            conn.commit()
            rowcount = cursor.rowcount
        finally:
            cursor.close()

        result: Dict[str, Any] = {"script": script, "rowcount": rowcount}
        if task_type == "procedure":
            # 最后一个结果集是脚本生成的返回值（SELECT @result）
            if result_sets and result_sets[-1]["rows"]:
                result["result"] = result_sets[-1]["rows"][0][0]
            # 其余为存储过程自身的 SELECT 输出（如 本次写入行数、数据日期）
            if len(result_sets) > 1:
                result["procedure_output"] = result_sets[:-1]

        return result
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass
