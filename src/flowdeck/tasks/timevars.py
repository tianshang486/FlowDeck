"""时间变量引擎：SQL 文本中的 ``${var}`` 占位符在执行时替换为真实时间值。

变量表（``data_date`` 遵循项目数据日期约定 = 当前日期 - 1，即 T-1）：

==== ========================= ====================
变量  含义                      格式
==== ========================= ====================
data_date  数据日期（T-1）      YYYY-MM-DD
today      当前日期             YYYY-MM-DD
now        当前时间             YYYY-MM-DD HH:MM:SS
==== ========================= ====================

- 未知变量直接抛 ValueError（宁可失败也不把 ``${xyz}`` 原样送进数据库
  引发难排查的 SQL 语法错误）；
- 手动运行 / 补数时可传入 overrides 覆盖任意变量（如 ``data_date`` 指定
  历史日期，实现补数回填）。
"""

import re
from datetime import datetime, timedelta
from typing import Dict, Optional

# 变量名规则：字母/下划线开头，仅含字母数字下划线
VAR_PATTERN = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}")

AVAILABLE_VARS = ("data_date", "today", "now")


def build_time_vars(
    overrides: Optional[Dict[str, str]] = None, now: Optional[datetime] = None
) -> Dict[str, str]:
    """构建本次执行的时间变量表；overrides 优先级最高（补数/手动覆盖）。"""
    now = now or datetime.now()
    values = {
        "data_date": (now.date() - timedelta(days=1)).strftime("%Y-%m-%d"),
        "today": now.strftime("%Y-%m-%d"),
        "now": now.strftime("%Y-%m-%d %H:%M:%S"),
    }
    if overrides:
        for name, value in overrides.items():
            if name not in values:
                raise ValueError(
                    f"未知的时间变量 {name}，可用变量: {', '.join(AVAILABLE_VARS)}"
                )
            values[name] = str(value)
    return values


def render_vars(text: str, values: Dict[str, str]) -> str:
    """把 ``${var}`` 占位符替换为变量值；出现未定义变量时报错。"""
    unknown = sorted({m.group(1) for m in VAR_PATTERN.finditer(text or "") if m.group(1) not in values})
    if unknown:
        raise ValueError(
            f"SQL 中存在未定义的时间变量: {', '.join('${' + n + '}' for n in unknown)}；"
            f"可用变量: {', '.join(AVAILABLE_VARS)}"
        )
    return VAR_PATTERN.sub(lambda m: values[m.group(1)], text or "")
