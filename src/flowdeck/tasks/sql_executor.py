"""SQL / 存储过程执行器（UI 任务使用）。

执行逻辑与 TotalScheduled 的 sql_scheduler 保持一致（成熟路径复用）：
- 存储过程：构建 ``EXEC @result = ...`` 脚本，显式 ``SET XACT_ABORT ON``
  保证出错回滚，收集结果集（每个最多保留 20 行防大结果集撑爆内存），
  最后一个结果集为脚本生成的返回值；
- SQL 脚本：直接执行返回 rowcount（DML 受影响行数，SELECT 恒为 0），
  返回行的语句（SELECT）附限量结果集 result_sets（每集最多 20 行）；
- ``${data_date}`` 等时间变量在执行时渲染（见 timevars），补数时可用
  overrides 覆盖为历史日期。
"""

import logging
import time
from typing import Any, Dict, List, Optional, Sequence

from flowdeck.tasks.timevars import build_time_vars, render_vars

PROC_OUTPUT_ROW_LIMIT = 20
"""每个结果集最多保留的行数（防内存爆）：存储过程输出与 SQL 脚本任务的
SELECT 结果共用此上限，定时任务不应依赖任务输出搬运海量数据"""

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
    var_defaults: Optional[Dict[str, str]] = None,
    var_names: Optional[Sequence[str]] = None,
):
    """渲染时间变量，返回 ``(最终SQL脚本, 存储过程参数)``。

    - sql 类型：渲染 SQL 脚本文本；
    - procedure 类型：存储过程名不渲染，字符串型参数值渲染（如
      ``{"数据日期": "${data_date}"}``）。
    var_overrides 用于补数/手动运行覆盖变量（如 data_date=2026-10-01）；
    var_defaults / var_names 传入任务声明的动态参数（默认值表 / 全部参数名），
    缺省 None 时行为与历史版本完全一致。
    """
    values = build_time_vars(
        var_overrides, now=now, declared=var_defaults, declared_names=var_names
    )

    if task_type == "procedure":
        rendered_params = {
            name: (
                render_vars(value, values, var_names) if isinstance(value, str) else value
            )
            for name, value in (params or {}).items()
        }
        return build_procedure_script(sql_text, rendered_params), rendered_params

    return render_vars(sql_text, values, var_names), None


def extract_odbc_driver(conn_str: str) -> Optional[str]:
    """从 ODBC 连接串解析 DRIVER= 值（关键字大小写不敏感，支持 {大括号} 写法）。

    连接串无 DRIVER 键时返回 None（此时无法判断驱动是否安装）。
    """
    for part in conn_str.split(";"):
        key, _, value = part.partition("=")
        if key.strip().upper() == "DRIVER" and value.strip():
            return value.strip().strip("{}") or None
    return None


# ---------------------------------------------------------------------------
# 数据源类型路由：三条执行路径（URL 形态自动分派，连接串零迁移）
#   1. pyodbc 路径（备选）：传统 ODBC 串（DRIVER=...;SERVER=...）与 mssql 系 URL
#   2. PEP 249 直连路径：MySQL/PG 自家精确支持的 drivername（pip 驱动直连，
#      支持 procedure 多结果集收集）
#   3. SQLAlchemy 通用方言路径：其余一切 URL（支持面由用户 pip 安装的
#      方言包决定，Airflow/Superset 同思路；仅支持 SQL 脚本任务）
# ---------------------------------------------------------------------------

# PEP 249 直连路径精确支持的 drivername →（import 模块名，驱动展示名，安装提示）。
# 其余 mysql+X / postgresql+X 变体（mysqlconnector、asyncpg 等）走 SQLAlchemy
# 通用路径按 URL 声明执行——绝不静默偷换用户声明的驱动。
MSSQL_INSTALL_HINT = 'pip install "flowdeck[mssql]"'
PEP249_DRIVERS = {
    "mysql": ("pymysql", "PyMySQL", 'pip install "flowdeck[mysql]"'),
    "mysql+pymysql": ("pymysql", "PyMySQL", 'pip install "flowdeck[mysql]"'),
    "postgresql": ("psycopg", "psycopg 3", 'pip install "flowdeck[postgres]"'),
    "postgresql+psycopg": ("psycopg", "psycopg 3", 'pip install "flowdeck[postgres]"'),
    "postgresql+psycopg2": ("psycopg2", "psycopg2", "pip install psycopg2-binary"),
}
"""drivername 精确映射（含安装提示）；install_hint 同时被 datasources 端点
下发给前端，保持单一事实源。psycopg2 不入 extras（存量生态，用户自装）。"""


def _url_drivername(conn_str: str) -> Optional[str]:
    """连接串若为 URL 形态，返回小写 drivername（scheme[+driver]），否则 None。"""
    s = conn_str.strip()
    if "://" not in s:
        return None
    return s.split("://", 1)[0].lower()


def datasource_kind(conn_str: str) -> str:
    """按连接串形态判断数据源类型：mysql / postgres / sqlalchemy / mssql。

    - URL 的 drivername 在 PEP249_DRIVERS 中 → mysql / postgres（直连路径，
      含 psycopg2；非 URL 的串一律按 ODBC 处理，MySQL/PG 必然是 URL 形态）；
    - 其余含 ``://`` 的 URL → ``sqlalchemy``（通用方言路径）；
      mssql 系 URL（mssql、mssql+pyodbc 等）→ mssql（pyodbc 路径）；
    - 其余（传统 ``SERVER=...;DRIVER=...`` ODBC 连接串）→ mssql。
    """
    s = conn_str.strip().lower()
    drivername = _url_drivername(s)
    if drivername is not None:
        if drivername in PEP249_DRIVERS:
            return "mysql" if drivername.startswith("mysql") else "postgres"
        if drivername.startswith("mssql"):
            return "mssql"
        return "sqlalchemy"
    return "mssql"


MSSQL_DEFAULT_DRIVER = "ODBC Driver 17 for SQL Server"


def build_conn_str(spec) -> str:
    """数据源模板 → 最终连接串。

    - mssql → 传统 ODBC 连接串（UID/PWD 用 ``{}`` 包裹防特殊字符）；
    - mysql / postgres → SQLAlchemy URL（``URL.create`` 自动编码密码中的
      特殊字符，如 ``@`` ``:`` ``/``）。
    """
    from sqlalchemy.engine import URL

    if spec.type == "mssql":
        parts = [
            "DRIVER={{{}}}".format(spec.driver or MSSQL_DEFAULT_DRIVER),
            "SERVER=" + spec.host + (f",{spec.port}" if spec.port else ""),
            f"DATABASE={spec.database}",
        ]
        if spec.username:
            parts.append(f"UID={spec.username}")
        if spec.password:
            parts.append("PWD={{{}}}".format(spec.password))
        parts.append("Connection Timeout=30")
        return ";".join(parts)

    url = URL.create(
        "mysql+pymysql" if spec.type == "mysql" else "postgresql+psycopg",
        username=spec.username,
        password=spec.password,
        host=spec.host,
        port=spec.port or (3306 if spec.type == "mysql" else 5432),
        database=spec.database,
        query={"charset": "utf8mb4"} if spec.type == "mysql" else {},
    )
    return url.render_as_string(hide_password=False)


def resolve_conn_str(value) -> str:
    """datasources 条目 → 最终连接串（str 原样 = 自定义逃生口；模板 → 转换）。"""
    return value if isinstance(value, str) else build_conn_str(value)


def _odbc_from_url(url: str) -> str:
    """把 mssql+pyodbc:// URL 转成传统 ODBC 连接串（pyodbc.connect 不吃 URL）。"""
    from sqlalchemy.engine import make_url

    u = make_url(url)
    # odbc_connect query 参数 = 已编码好的完整 ODBC 串（SQLAlchemy 官方用法）
    odbc = u.query.get("odbc_connect")
    if odbc:
        return odbc
    parts: List[str] = []
    if u.host:
        parts.append(f"SERVER={u.host}" + (f",{u.port}" if u.port else ""))
    if u.database:
        parts.append(f"DATABASE={u.database}")
    if u.username:
        parts.append(f"UID={u.username}")
    if u.password is not None:
        parts.append(f"PWD={u.password}")
    for key, value in u.query.items():
        if key == "driver":
            parts.append(f"DRIVER={{{value}}}")
        elif key != "odbc_connect":
            parts.append(f"{key.upper()}={{{value}}}")
    return ";".join(parts)


def datasource_driver_info(value) -> "tuple[str, Optional[str]]":
    """返回 ``(kind, 驱动展示名或 None)``，供 datasources 端点做可用性标注。

    value 为字符串（自定义连接串）或 DatasourceSpec 模板。URL 形态按
    drivername 精确给出驱动名（PyMySQL / psycopg 3 / psycopg2 / 方言名）。
    """
    if not isinstance(value, str):
        # 模板式：type 即 kind，驱动名固定（mssql 缺省驱动可被 spec.driver 覆盖）
        if value.type == "mssql":
            return "mssql", value.driver or MSSQL_DEFAULT_DRIVER
        return value.type, "PyMySQL" if value.type == "mysql" else "psycopg 3"

    kind = datasource_kind(value)
    drivername = _url_drivername(value)
    if drivername is not None:
        if drivername in PEP249_DRIVERS:
            return kind, PEP249_DRIVERS[drivername][1]
        if kind == "sqlalchemy":
            return kind, drivername
        # mssql 系 URL：转换后解析 DRIVER= 展示
        odbc_str = _odbc_from_url(value.strip())
        return "mssql", extract_odbc_driver(odbc_str)
    if kind in ("mysql", "postgres"):
        # 理论不可达（kind 路由要求 URL 形态），兜底不误标
        return kind, None
    return "mssql", extract_odbc_driver(value)


def sqlalchemy_dialect_installed(conn_str: str) -> bool:
    """探测连接串的 SQLAlchemy 方言是否已安装（不建立真实连接）。

    create_engine 在方言未注册时立即抛 NoSuchModuleError（import 阶段），
    方言已注册但 DBAPI pip 包未装时抛 ModuleNotFoundError，均不触碰网络；
    其余异常（如 URL 参数问题）视为方言可用，由执行期报错。
    """
    from sqlalchemy import create_engine
    from sqlalchemy.exc import NoSuchModuleError

    try:
        create_engine(conn_str.strip())
        return True
    except NoSuchModuleError:
        # 方言未注册（scheme 完全未知，如 foo://）
        return False
    except ModuleNotFoundError:
        # 方言已注册但其 DBAPI pip 包未装（如 postgresql+psycopg 缺 psycopg）
        return False
    except Exception:
        # 方言已解析（非方言/驱动问题，如参数校验失败）→ 视为已安装
        return True


# 连接异常中出现这些特征 = 系统 ODBC 驱动缺失（pyodbc 库本身已装好）：
# Windows Driver Manager 报 "Data source name not found and no default driver
# specified"（SQLSTATE IM002），unixODBC 报 "Can't open lib ..."（IM003）。
_ODBC_DRIVER_MISSING_MARKERS = (
    "data source name not found",
    "can't open lib",
    "specified driver could not be loaded",
    "im002",
    "im003",
)

_ODBC_DOWNLOAD_URL = (
    "https://learn.microsoft.com/zh-cn/sql/connect/odbc/download-odbc-driver-for-sql-server"
)


def _driver_missing_hint(exc: Exception, driver: Optional[str]) -> Optional[str]:
    """连接异常若源于系统 ODBC 驱动缺失，返回可操作的中文提示，否则 None。

    SQL Server 驱动缺失给微软官方下载链接；其他数据库（如 ClickHouse、
    达梦等走 ODBC 逃生口的库）给通用指引，避免误导去装微软驱动。
    """
    text = str(exc).lower()
    if not any(marker in text for marker in _ODBC_DRIVER_MISSING_MARKERS):
        return None
    target = f"（连接串要求驱动：{driver}）" if driver else ""
    if driver and "sql server" not in driver.lower():
        return (
            f"系统未安装所需的 ODBC 驱动{target}。pyodbc 只是 Python 库，"
            "还需在服务器上安装该数据库对应的系统级 ODBC 驱动（请查阅该"
            "数据库官方文档的下载与安装说明）"
        )
    return (
        f"系统未安装所需的 ODBC 驱动{target}。pyodbc 只是 Python 库，"
        "还需在服务器上安装 Microsoft ODBC Driver for SQL Server"
        "（Windows 不自带），下载地址：" + _ODBC_DOWNLOAD_URL
    )


def execute_sql_task(
    conn_str: str,
    task_type: str,
    sql_text: str,
    params: Optional[Dict[str, Any]] = None,
    var_overrides: Optional[Dict[str, str]] = None,
    var_defaults: Optional[Dict[str, str]] = None,
    var_names: Optional[Sequence[str]] = None,
) -> Dict[str, Any]:
    """执行一次 SQL / 存储过程任务（同步阻塞，调用方负责放线程池）。

    返回 ``{"script": 渲染后脚本, "rowcount": ...}``；SQL 脚本任务对返回
    行的语句（SELECT）附 ``"result_sets": [{"columns", "rows"}, ...]``（每集
    限量 PROC_OUTPUT_ROW_LIMIT 行）；存储过程任务另有 ``"result"`` 返回值
    与 ``"procedure_output"``。连接或执行失败时抛异常（由任务框架记录并
    决定重试/失败）。var_defaults / var_names 传声明式动态参数（见 paramdefs）。
    """
    script, _ = render_task_sql(
        task_type, sql_text, params, var_overrides, var_defaults=var_defaults, var_names=var_names
    )
    kind = datasource_kind(conn_str)
    if kind == "mssql":
        return _execute_mssql(conn_str, task_type, script)
    if kind == "sqlalchemy":
        return _execute_sqlalchemy(conn_str, task_type, script)
    return _execute_pep249(kind, conn_str, task_type, script)


# ---------------------------------------------------------------------------
# 连通性测试（UI「测试连接」按钮）：与任务执行走完全相同的连接路径和
# 错误转译链——测得过 = 任务执行时连得上（DolphinScheduler 保存前测试同思路）
# ---------------------------------------------------------------------------


def _test_ping(conn) -> None:
    """在已建立的 PEP 249 连接上执行 SELECT 1（mssql / 直连路径共用）。"""
    cursor = conn.cursor()
    try:
        cursor.execute("SELECT 1")
        cursor.fetchone()
    finally:
        cursor.close()


def test_connection(conn_str: str) -> Dict[str, Any]:
    """测试数据源连通性：建立真实连接并执行 SELECT 1。

    返回 ``{"ok": True, "elapsed_ms": ...}`` 或 ``{"ok": False, "error":
    中文提示, "elapsed_ms": ...}``——测试失败不是异常，由调用方（测试
    端点）直接下发前端展示。错误转译复用三条执行路径（方言未装 / pip
    驱动缺失 / 系统 ODBC 驱动缺失均已转译为可操作提示）。
    """
    start = time.monotonic()

    def _elapsed() -> int:
        return round((time.monotonic() - start) * 1000)

    try:
        kind = datasource_kind(conn_str)
        if kind == "mssql":
            conn = _mssql_connect(conn_str)
            try:
                _test_ping(conn)
            finally:
                _close_quietly(conn)
        elif kind == "sqlalchemy":
            # select(1) 由 SQLAlchemy 编译为各方言正确写法（如 Oracle
            # 自动加 FROM DUAL），无裸 SQL 方言兼容问题
            from sqlalchemy import select

            engine = _get_engine(conn_str)
            with engine.connect() as conn:
                conn.execute(select(1))
        else:
            conn = _pep249_connect(kind, conn_str)
            try:
                _test_ping(conn)
            finally:
                _close_quietly(conn)
        return {"ok": True, "elapsed_ms": _elapsed()}
    except Exception as exc:
        return {
            "ok": False,
            "error": str(exc) or exc.__class__.__name__,
            "elapsed_ms": _elapsed(),
        }


def _result_from_sets(
    script: str,
    rowcount: int,
    result_sets: List[Dict[str, Any]],
    task_type: str,
) -> Dict[str, Any]:
    """按任务类型整理返回结构（各驱动路径共用）。"""
    result: Dict[str, Any] = {"script": script, "rowcount": rowcount}
    if task_type == "procedure":
        # 最后一个结果集是脚本生成的返回值（SELECT @result）
        if result_sets and result_sets[-1]["rows"]:
            result["result"] = result_sets[-1]["rows"][0][0]
        # 其余为存储过程自身的 SELECT 输出（如 本次写入行数、数据日期）
        if len(result_sets) > 1:
            result["procedure_output"] = result_sets[:-1]
    elif result_sets:
        # SQL 脚本任务：返回行的语句（SELECT）限量采集，写操作无结果集
        result["result_sets"] = result_sets
    return result


def _fetch_result_sets(cursor, row_limit: int) -> List[Dict[str, Any]]:
    """遍历当前游标的所有结果集（每个最多保留 row_limit 行防内存爆）。"""
    result_sets: List[Dict[str, Any]] = []
    while True:
        if cursor.description is not None:
            columns = [d[0] for d in cursor.description]
            rows = [
                [_json_safe(v) for v in row]
                for row in cursor.fetchmany(row_limit)
            ]
            result_sets.append({"columns": columns, "rows": rows})
        if not cursor.nextset():
            break
    return result_sets


# ---------------------------------------------------------------------------
# SQLAlchemy 通用方言路径
# ---------------------------------------------------------------------------

_engine_cache: Dict[str, Any] = {}
"""engine 全局缓存（key=连接串）：调度任务高频执行同一数据源时复用连接池
（TCP/认证握手只做一次），datasources 为启动期加载（改配置需重启），缓存
不存在失效问题。pool_pre_ping 借出前探活，数据库重启后的死连接自动重建。"""


def _get_engine(conn_str: str):
    """取（或建并缓存）engine；方言未装/依赖不完整时给出可操作的中文提示。

    - NoSuchModuleError：方言包本体未安装；
    - ImportError：方言包在但依赖不完整（如 pyhive 缺 thrift）——两类都
      转译，避免用户面对英文 traceback 猜谜。
    """
    import atexit

    from sqlalchemy import create_engine
    from sqlalchemy.exc import NoSuchModuleError

    key = conn_str.strip()
    engine = _engine_cache.get(key)
    if engine is not None:
        return engine

    try:
        engine = create_engine(key, pool_pre_ping=True)
    except NoSuchModuleError as exc:
        raise RuntimeError(
            "连接串的 SQLAlchemy 方言未安装：请 pip 安装对应数据库的"
            " SQLAlchemy 方言包（如 clickhouse-connect / oracledb，参考"
            "该数据库官方文档），安装后重启服务"
        ) from exc
    except ImportError as exc:
        raise RuntimeError(
            "连接串的 SQLAlchemy 方言包已安装但其依赖不完整"
            f"（缺失：{exc}）。请参考该方言包文档补齐依赖（常见如"
            " thrift / sasl 等纯 Python 依赖），补齐后重启服务"
        ) from exc

    if not _engine_cache:
        # 首个 engine 入缓存时注册退出清理（只注册一次）
        atexit.register(_dispose_all_engines)
    _engine_cache[key] = engine
    return engine


def _dispose_all_engines() -> None:
    for engine in _engine_cache.values():
        try:
            engine.dispose()
        except Exception:
            pass
    _engine_cache.clear()


def _execute_sqlalchemy(
    conn_str: str, task_type: str, script: str
) -> Dict[str, Any]:
    """通用 SQLAlchemy 方言路径：支持面由用户 pip 安装的方言包决定。

    业界标准做法（Airflow/Superset 同款思路）：框架不维护方言映射，
    SQLAlchemy 经 entry points 自动识别一切已安装方言（clickhouse-connect、
    oracledb、db-dm 等）。仅支持 SQL 脚本任务——存储过程各库语法差异大
    （EXEC/CALL/BEGIN-END），仍走对应库的专用路径。

    连接超时：方言各异无法统一内置，建议在 URL query 写 connect_timeout
    （如 ``clickhouse+connect://h/db?connect_timeout=30``），整体兜底
    由任务的 timeout_seconds 保证。多语句脚本受方言限制（多数驱动仅单
    语句），报错原样抛出——不做按分号拆分的危险行为。
    """
    from sqlalchemy import text

    if task_type == "procedure":
        raise ValueError(
            "SQLAlchemy 通用连接串不支持存储过程任务（各库过程语法差异大），"
            "请改用 SQL 脚本任务，或为该库配置 ODBC 连接串（pyodbc 备选路径）"
        )

    engine = _get_engine(conn_str)
    with engine.connect() as conn:
        result = conn.execute(text(script))
        # SELECT 型 rowcount 多为 -1（不可靠），归一为 0；DML 型正常
        rowcount = result.rowcount or 0
        if rowcount < 0:
            rowcount = 0
        out: Dict[str, Any] = {"script": script, "rowcount": rowcount}
        if result.returns_rows:
            # 与专用路径语义对齐：返回行的语句限量采集（防内存爆），
            # 空结果也带 columns（与 _fetch_result_sets 行为一致）
            columns = list(result.keys())
            rows = [
                [_json_safe(v) for v in row]
                for row in result.fetchmany(PROC_OUTPUT_ROW_LIMIT)
            ]
            out["result_sets"] = [{"columns": columns, "rows": rows}]
        conn.commit()
    return out


def _close_quietly(conn) -> None:
    """关闭连接（已建立的连接 close 报错不影响主流程，静默吞掉）。"""
    try:
        conn.close()
    except Exception:
        pass


def _mssql_connect(conn_str: str):
    """建立 SQL Server 连接（pyodbc）：传统 ODBC 连接串或 mssql+pyodbc:// URL。

    pyodbc 库缺失与系统 ODBC 驱动缺失转译为可操作中文提示，其余
    （登录失败/超时等）原样抛出。执行路径与测试连接共用（同一转译链）。
    """
    try:
        import pyodbc
    except ImportError as exc:  # 未安装 pyodbc 时给出可操作的提示
        raise RuntimeError(
            "SQL Server 数据源需要 pyodbc 驱动库（pip 包，按需安装）："
            f"{MSSQL_INSTALL_HINT}，安装后重启服务；运行还需目标数据库的"
            "系统级 ODBC Driver"
        ) from exc

    odbc_str = (
        _odbc_from_url(conn_str.strip())
        if conn_str.strip().lower().startswith("mssql")
        else conn_str
    )
    try:
        return pyodbc.connect(odbc_str, timeout=30)
    except Exception as exc:
        # 仅转译「系统 ODBC 驱动缺失」类错误；登录失败/超时等原样抛出
        hint = _driver_missing_hint(exc, extract_odbc_driver(odbc_str))
        if hint:
            raise RuntimeError(hint) from exc
        raise


def _execute_mssql(
    conn_str: str, task_type: str, script: str
) -> Dict[str, Any]:
    """SQL Server 路径（pyodbc）：传统 ODBC 连接串或 mssql+pyodbc:// URL。

    执行逻辑与 TotalScheduled 的 sql_scheduler 保持一致（成熟路径复用）：
    显式 SET XACT_ABORT ON 保证出错回滚；存储过程任务收集结果集。
    """
    conn = None
    try:
        conn = _mssql_connect(conn_str)
        cursor = conn.cursor()
        try:
            cursor.execute(script)

            # 结果集限量采集（PROC_OUTPUT_ROW_LIMIT 防内存爆）：存储过程任务
            # 收集过程输出与返回值；SQL 脚本任务对返回行的语句（SELECT）保留
            # 前 N 行，写操作无结果集自然为空
            result_sets = _fetch_result_sets(cursor, PROC_OUTPUT_ROW_LIMIT)

            conn.commit()
            rowcount = cursor.rowcount
        finally:
            cursor.close()

        return _result_from_sets(script, rowcount, result_sets, task_type)
    finally:
        _close_quietly(conn)


def _pep249_connect(kind: str, conn_str: str):
    """建立 MySQL / PostgreSQL 直连（PEP 249）。

    按 URL 的 drivername 精确选驱动（绝不静默偷换）：pymysql / psycopg 3 /
    psycopg2。连接参数由 SQLAlchemy URL 解析，URL query（charset、ssl、
    application_name 等）完整透传给驱动——用户显式声明优先于内置默认
    connect_timeout=30。凭证不出配置文件。执行路径与测试连接共用。
    """
    import importlib

    from sqlalchemy.engine import make_url

    drivername = _url_drivername(conn_str)
    module_name, display, install_hint = PEP249_DRIVERS[drivername]
    try:
        driver = importlib.import_module(module_name)
    except ImportError as exc:
        raise RuntimeError(
            f"数据源类型为 {kind}（驱动：{display}），需要安装对应的"
            f" Python 驱动库（pip 包，无需系统级驱动）：{install_hint}，"
            "安装后重启服务"
        ) from exc

    u = make_url(conn_str.strip())
    # 数据库参数名：pymysql=database，psycopg/psycopg2=dbname
    db_key = "database" if module_name == "pymysql" else "dbname"
    conn_kwargs = {
        "host": u.host,
        "port": u.port or (3306 if kind == "mysql" else 5432),
        "user": u.username,
        "password": u.password,
        db_key: u.database,
        "connect_timeout": 30,
    }
    conn_kwargs = {k: v for k, v in conn_kwargs.items() if v is not None}
    # URL query 完整透传（值保持字符串，出错显式抛优于静默丢弃）；
    # 用户显式声明覆盖内置默认（如 connect_timeout）
    conn_kwargs.update(u.query)
    try:
        return driver.connect(**conn_kwargs)
    except Exception as exc:
        # 驱动库本身 pip 可装，连接失败基本是地址/凭证/网络问题，原样抛出
        raise RuntimeError(f"连接 {kind} 数据源失败：{exc}") from exc


def _execute_pep249(
    kind: str, conn_str: str, task_type: str, script: str
) -> Dict[str, Any]:
    """MySQL / PostgreSQL 直连路径：纯 Python pip 驱动（PEP 249）。

    结果集语义与 SQL Server 路径一致：限量采集（存储过程任务收集过程
    输出与返回值，SQL 脚本任务保留 SELECT 前 N 行；多结果集经 nextset 遍历）。
    """
    conn = None
    try:
        conn = _pep249_connect(kind, conn_str)
        cursor = conn.cursor()
        try:
            cursor.execute(script)

            result_sets = _fetch_result_sets(cursor, PROC_OUTPUT_ROW_LIMIT)

            conn.commit()
            rowcount = cursor.rowcount
        finally:
            cursor.close()

        return _result_from_sets(script, rowcount, result_sets, task_type)
    finally:
        _close_quietly(conn)
