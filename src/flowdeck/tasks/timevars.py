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
  历史日期，实现补数回填）；
- 任务还可以用「声明式动态参数」扩展可用变量（见 ``paramdefs``）：
  ``declared`` 传入参数默认值表、``declared_names`` 传入全部已声明参数名，
  合法变量名 = 内置变量 ∪ 已声明参数，未声明的名字仍然报错。
"""

import re
from datetime import datetime, timedelta
from typing import Dict, Optional, Sequence, Tuple

# 变量名规则：字母/下划线开头，仅含字母数字下划线
VAR_PATTERN = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}")

AVAILABLE_VARS = ("data_date", "today", "now")


def build_time_vars(
    overrides: Optional[Dict[str, str]] = None,
    now: Optional[datetime] = None,
    declared: Optional[Dict[str, str]] = None,
    declared_names: Optional[Sequence[str]] = None,
) -> Dict[str, str]:
    """构建本次执行的变量表；overrides 优先级最高（补数/手动覆盖）。

    优先级：overrides（运行/补数传入）> ``declared``（参数默认值）> 内置默认值。
    ``declared`` / ``declared_names`` 缺省为 None 时行为与历史版本完全一致。

    默认值/传入值里的 ``${引用}`` 会递归展开为实际值（如默认值
    ``${data_date}`` → 实际数据日期，补数覆盖 ``data_date`` 后自动跟随）；
    引用未定义变量或循环引用时明确报错（环给出完整引用链），
    绝不把占位符原样送进任务主体。
    """
    now = now or datetime.now()
    values = {
        "data_date": (now.date() - timedelta(days=1)).strftime("%Y-%m-%d"),
        "today": now.strftime("%Y-%m-%d"),
        "now": now.strftime("%Y-%m-%d %H:%M:%S"),
    }
    values.update({name: str(value) for name, value in (declared or {}).items()})

    allowed = set(AVAILABLE_VARS) | set(values) | set(declared_names or ())

    for name, value in (overrides or {}).items():
        if name not in allowed:
            raise ValueError(
                f"未知的时间变量 {name}，可用变量: {', '.join(sorted(allowed))}"
            )
        values[name] = str(value)

    # 嵌套引用展开（声明默认值 / 传入值里允许写 ${内置变量} 或 ${其他参数}）：
    # 递归展开 + 记忆化 + 引用链查环。每个名字至多解析一次（有界 O(名字数)），
    # 无迭代轮次、与字典顺序无关；环在递归入口即被识别并报出完整链路，
    # 未知名当场报错，绝不静默保留占位符。
    resolved: Dict[str, str] = {k: v for k, v in values.items() if "${" not in v}

    def _expand(text: str, chain: Tuple[str, ...]) -> str:
        def _sub(match: "re.Match[str]") -> str:
            ref = match.group(1)
            if ref in resolved:
                return resolved[ref]
            if ref in chain:
                cycle = chain[chain.index(ref):] + (ref,)
                raise ValueError("变量存在循环嵌套引用: " + " -> ".join(cycle))
            if ref in values:
                resolved[ref] = _expand(values[ref], (*chain, ref))
                return resolved[ref]
            raise ValueError(
                f"变量值里的嵌套引用 ${{{ref}}} 指向未定义的变量"
                + (f"（引用自: {' -> '.join(chain)}）" if chain else "")
            )

        return VAR_PATTERN.sub(_sub, text)

    for name, value in values.items():
        if "${" in value:
            resolved[name] = _expand(value, (name,))
    return resolved


def render_vars(
    text: str,
    values: Dict[str, str],
    names: Optional[Sequence[str]] = None,
) -> str:
    """把 ``${var}`` 占位符替换为变量值；出现未定义变量时报错。

    ``names`` = 已声明但本次未取到值的参数名，仅用于让错误文案区分
    「参数未提供」与「变量名写错」两种情况。
    """
    unknown = sorted({m.group(1) for m in VAR_PATTERN.finditer(text or "") if m.group(1) not in values})
    if unknown:
        declared = set(names or ())
        missing_params = [n for n in unknown if n in declared]
        undefined = [n for n in unknown if n not in declared]
        parts = []
        if missing_params:
            parts.append(
                "参数未提供: "
                + ", ".join(missing_params)
                + "（请在「立即运行」中传入，或为该参数设置默认值）"
            )
        if undefined:
            parts.append(
                "未定义的变量: "
                + ", ".join("${" + n + "}" for n in undefined)
                + "；可用变量: "
                + ", ".join(AVAILABLE_VARS)
            )
        raise ValueError("；".join(parts))
    return VAR_PATTERN.sub(lambda m: values[m.group(1)], text or "")
