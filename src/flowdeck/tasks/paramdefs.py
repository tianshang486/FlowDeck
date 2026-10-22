"""声明式动态参数：任务自定义 ``${参数名}`` 变量的定义与取值解析。

四类任务（sql / procedure / http / python）共用一套语义——任务声明一张
参数表（``name`` / ``default`` / ``required`` / ``description``），参数既可
在任务主体文本（SQL 脚本、URL/query/header/body、Python 脚本、存储过程
参数值）里用 ``${参数名}`` 引用，也会自动出现在「立即运行」弹窗中。

取值优先级：**本次运行/补数传入 > 参数默认值 > 内置时间变量默认值**
（``data_date`` / ``today`` / ``now`` 始终内置，见 ``timevars``）。

参数名规则与 ``${...}`` 占位符一致（字母/下划线开头，仅含字母数字下划线），
以保证参数名一定能被占位符引用到。
"""

import json
import re
from typing import Any, Dict, List, Optional, Sequence, Type

from pydantic import BaseModel, ConfigDict, Field, ValidationError, create_model

_SAFE_IDENTIFIER = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


class ParamDef(BaseModel):
    """单个动态参数定义。"""

    name: str
    """参数名（也即 ``${name}`` 占位符里的名字）"""
    default: Optional[str] = None
    """默认值（支持嵌套内置变量，如 ``${data_date}``）；空 = 无默认值"""
    required: bool = False
    """必填：本次运行/补数未传入且无默认值时，执行前明确报错"""
    description: str = ""
    """用途说明（显示在「立即运行」弹窗与编辑页）"""

    model_config = ConfigDict(extra="forbid")
    """未知字段直接报错（防 defualt 之类拼错静默失效）"""

    def validate_name(self) -> None:
        if not _SAFE_IDENTIFIER.match(self.name or ""):
            raise ValueError(
                f"参数名 `{self.name}` 无效：须以字母或下划线开头，"
                "只能包含字母、数字、下划线（需与 ${参数名} 占位符一致）"
            )


def _error_summary(exc: ValidationError) -> str:
    """把 pydantic 校验错误压成一行中文摘要（422 详情用）。"""
    first = exc.errors()[0] if exc.errors() else {}
    loc = ".".join(str(p) for p in first.get("loc", ()))
    msg = first.get("msg", "格式错误")
    return f"{loc}: {msg}" if loc else str(msg)


def parse_param_defs(raw: Optional[str]) -> List[ParamDef]:
    """解析 ``param_defs_json`` 列 → ParamDef 列表；非法时抛 ValueError（中文）。"""
    if not raw or not raw.strip():
        return []

    try:
        data = json.loads(raw)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"参数定义 JSON 无效: {exc}") from exc

    if not isinstance(data, list):
        raise ValueError("参数定义必须是 JSON 数组（每个元素是一个参数）")

    defs: List[ParamDef] = []
    seen = set()
    for index, item in enumerate(data, 1):
        if not isinstance(item, dict):
            raise ValueError(f"第 {index} 个参数定义无效：必须是 JSON 对象")
        try:
            item_def = ParamDef.model_validate(item)
        except ValidationError as exc:
            raise ValueError(
                f"第 {index} 个参数定义无效（{_error_summary(exc)}）"
            ) from exc
        item_def.validate_name()
        if item_def.name in seen:
            raise ValueError(f"参数名重复：{item_def.name}")
        seen.add(item_def.name)
        defs.append(item_def)

    return defs


def legacy_params_to_defs(params: Optional[Dict[str, Any]]) -> List[ParamDef]:
    """旧存储过程平铺参数 → 参数定义（向后兼容）。

    老版本 procedure 任务的参数只有 ``params_json`` 一张平铺表，没有
    ``param_defs_json``。这里把这些键名转成参数定义，使其同样可作为
    ``${键名}`` 引用并在运行弹窗中出现；键名不是合法标识符（如中文
    存储过程参数名）的跳过——它们本来就无法写进 ``${}`` 占位符。
    """
    defs: List[ParamDef] = []
    for name, value in (params or {}).items():
        if not _SAFE_IDENTIFIER.match(str(name)):
            continue
        defs.append(ParamDef(name=str(name), default=str(value)))
    return defs


def param_defaults(defs: Sequence[ParamDef]) -> Dict[str, str]:
    """参数名 → 默认值（只含写了默认值的；供 ``build_time_vars`` 合并）。"""
    return {
        d.name: str(d.default)
        for d in defs
        if d.default is not None and d.default != ""
    }


def param_names(defs: Sequence[ParamDef]) -> List[str]:
    """全部已声明参数名（含无默认值的，用于占位符合法名与错误文案）。"""
    return [d.name for d in defs]


def ensure_required(
    defs: Sequence[ParamDef], values: Dict[str, str]
) -> None:
    """必填参数在最终取值表里缺位 → 执行前报错（中文，指明参数名）。"""
    missing = [d.name for d in defs if d.required and not values.get(d.name)]
    if missing:
        raise ValueError(
            "缺少必填参数: "
            + ", ".join(missing)
            + "（请在「立即运行」中传入，或为该参数设置默认值）"
        )


def build_param_model(task_id: str, defs: Sequence[ParamDef]) -> Type[BaseModel]:
    """按参数定义动态生成该任务的运行参数模型（pydantic.create_model）。

    生成后交给 ``Pipeline(params=...)``：``GET /api/pipelines/{id}`` 的
    ``params_schema`` 会自动带上这些自定义参数，「立即运行」弹窗无需改动
    即可收集它们（它们是 Extra 之外的真实字段，前端已有的 schema 驱动表单
    直接生效）。

    ``data_date`` 仍显式声明（补数/手动运行指定历史日期最常用）；
    ``extra="allow"`` 保留手工透传额外变量的能力（受合法名白名单约束）。
    """
    fields: Dict[str, Any] = {
        "data_date": (
            Optional[str],
            Field(default=None, description="数据日期（T-1），补数时逐日指定"),
        ),
    }
    for d in defs:
        if d.name == "data_date":
            continue
        if d.required and not d.default:
            # 必填且无默认值 → 真实 required 字段：params_schema.required 带上它，
            # 「立即运行」弹窗渲染红星并在提交前拦截（空值根本发不出去）；
            # 定时/无参运行则由执行器校验落 FAILED（无人值守无法补参，与海豚调度一致）
            fields[d.name] = (
                str,
                Field(title=d.name, description=d.description or d.name),
            )
        else:
            fields[d.name] = (
                Optional[str],
                Field(default=d.default, title=d.name, description=d.description or d.name),
            )

    safe_id = re.sub(r"[^A-Za-z0-9_]", "_", str(task_id))
    return create_model(
        f"UIPipelineParams_{safe_id}",
        __config__=ConfigDict(extra="allow"),
        **fields,
    )
