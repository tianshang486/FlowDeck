"""按用声明：从任务主体静态提取参数建议（解析不执行，运行链路零改动）。

背景：参数表（param_defs）要求「先声明再使用」，手填成本高；本模块从任务主体
反推参数建议，前端 diff 后由用户确认合并。成熟产品的同思路：Prefect 从函数签名
推导参数、DolphinScheduler 把过程/查询做进同一 SQL 表单——声明自动化而非双轨制。

两种提取器：
- python：``ast.parse`` 静态解析 ``params`` 的读取写法（不执行代码，注释与字符串
  里的假调用天然不进 AST）；``params['x']`` → 必填，``params.get('x', 字面量)``
  → 选填 + 默认值；
- ``${var}`` 文本世界（sql / procedure / http）：正则提取占位符名，内置时间变量
  （data_date / today / now）不算参数。

提取结果只是「建议」：参数表仍是唯一事实源，必填/默认值语义、取值优先级
（运行传入 > 默认 > 内置）完全不变。识别不了的写法（动态键、非字面量默认值、
对 params 重新赋值）如实标注「无法识别」，绝不猜。
"""

import ast
import re
from typing import Any, Dict, List, Optional

# 内置时间变量：始终可用，不作为「需要声明的参数」提示
BUILTIN_VARS = ("data_date", "today", "now")

# ${name} 占位符：与 timevars 的渲染语义一致（字母/下划线开头）
_VAR_RE = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}")

# Python 字面量默认值只接受这些类型（str()/None 之外拒绝猜测）
_LITERAL_TYPES = (str, int, float, bool)


def _blank(task_type: str) -> Dict[str, Any]:
    return {
        "task_type": task_type,
        "syntax_ok": True,
        "syntax_error": None,
        "reassigned": False,
        "params": [],
        "unresolved": [],
    }


def _is_params(node: ast.AST) -> bool:
    return isinstance(node, ast.Name) and node.id == "params"


def _literal_to_str(value: Any) -> Optional[str]:
    """字面量 → 默认值字符串；None 视为「无默认」，其余按 str() 收敛。"""
    if value is None:
        return None
    if isinstance(value, _LITERAL_TYPES):
        return str(value)
    return None


def extract_from_python(script: str) -> Dict[str, Any]:
    """AST 静态解析脚本对 params 的读取，产出参数建议。

    识别：
    - ``params['x']`` / ``params["x"]`` → 必填参数 x
    - ``params.get('x')`` → 选填参数 x（无默认）
    - ``params.get('x', 字面量)`` / ``params.get('x', default=字面量)`` → 选填 + 默认值
    不猜：动态键、非字面量默认值、对 params 重新赋值 → unresolved / reassigned 标注。
    """
    result = _blank("python")
    try:
        tree = ast.parse(script)
    except SyntaxError as exc:
        result["syntax_ok"] = False
        result["syntax_error"] = f"第 {exc.lineno} 行: {exc.msg}"
        return result

    found: Dict[str, Dict[str, Any]] = {}
    unresolved: List[str] = []
    reassigned = False

    def record(name: str, line: int, required: Optional[bool] = None, default: Optional[str] = ...) -> None:
        """合并同名建议：直接下标访问的必填语义优先，默认值取最后一次出现的。"""
        item = found.setdefault(
            name, {"name": name, "required": False, "default": "", "line": line}
        )
        if required is True:
            item["required"] = True
        if default is not ... and default is not None:
            item["default"] = default

    for node in ast.walk(tree):
        # params = ... / params: dict = ... 重新赋值 → 提取结果不可信，如实标注
        if isinstance(node, ast.Assign):
            if any(isinstance(t, ast.Name) and t.id == "params" for t in node.targets):
                reassigned = True
            continue
        if isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name) and node.target.id == "params":
            reassigned = True
            continue

        # params['x']（直接下标 = 必填语义）
        if isinstance(node, ast.Subscript):
            if _is_params(node.value):
                line = getattr(node, "lineno", 0)
                sl = node.slice
                if isinstance(sl, ast.Constant) and isinstance(sl.value, str):
                    record(sl.value, line, required=True)
                else:
                    unresolved.append(f"第 {line} 行: params[动态键] 无法静态识别")
            continue

        # params.get('x'[, default])
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            if node.func.attr == "get" and _is_params(node.func.value):
                line = getattr(node, "lineno", 0)
                if not node.args or not isinstance(node.args[0], ast.Constant) or not isinstance(
                    node.args[0].value, str
                ):
                    unresolved.append(f"第 {line} 行: params.get(动态键) 无法静态识别")
                    continue
                name = node.args[0].value
                default: Optional[str] = None
                if len(node.args) > 1:
                    default = _literal_to_str(node.args[1].value)
                    if default is None and node.args[1].value is not None:
                        unresolved.append(f"第 {line} 行: params.get('{name}', 非字面量) 默认值无法确定")
                for kw in node.keywords:
                    if kw.arg == "default":
                        default = _literal_to_str(kw.value.value) if isinstance(kw.value, ast.Constant) else None
                        if default is None and not (isinstance(kw.value, ast.Constant) and kw.value.value is None):
                            unresolved.append(f"第 {line} 行: params.get('{name}', default=非字面量) 无法确定")
                record(name, line, required=False, default=default if default is not None else "")
                continue

    result["reassigned"] = reassigned
    result["params"] = sorted(found.values(), key=lambda item: item["line"])
    result["unresolved"] = unresolved
    return result


def extract_from_texts(task_type: str, texts: List[str]) -> Dict[str, Any]:
    """``${var}`` 文本世界（sql / procedure / http）：正则提取占位符名。

    内置时间变量不算参数；按首现顺序去重。占位符世界无法推断必填/默认
    （缺值在渲染期已明确报错），统一建议为必填、无默认，由用户在参数表调整。
    """
    result = _blank(task_type)
    seen: Dict[str, int] = {}
    for text in texts:
        if not text:
            continue
        for match in _VAR_RE.finditer(text):
            name = match.group(1)
            if name in BUILTIN_VARS:
                continue
            seen.setdefault(name, 0)
    result["params"] = [
        {"name": name, "required": True, "default": "", "line": None} for name in seen
    ]
    return result


def extract_task_params(
    task_type: str,
    sql_text: str = "",
    request: Optional[Dict[str, Any]] = None,
    extra_texts: Optional[List[str]] = None,
) -> Dict[str, Any]:
    """按任务类型分派提取（编辑期辅助，不执行任何主体内容）。"""
    extra = [t for t in (extra_texts or []) if t]
    if task_type == "python":
        return extract_from_python(sql_text or "")
    if task_type in ("sql", "procedure"):
        return extract_from_texts(task_type, [sql_text or "", *extra])
    if task_type == "http":
        texts: List[str] = list(extra)
        if request:
            texts.append(str(request.get("url") or ""))
            for section in ("query", "headers", "form", "multipart"):
                for pair in request.get(section) or []:
                    if isinstance(pair, dict):
                        texts.append(str(pair.get("value") or ""))
            body = request.get("body") or {}
            if isinstance(body, dict):
                texts.append(str(body.get("json") or ""))
                texts.append(str(body.get("text") or ""))
        return extract_from_texts(task_type, texts)
    raise ValueError(f"参数提取仅支持 sql / procedure / http / python 类型")
