"""从 flowdeck.config.Settings 自动生成 flowdeck.config.example.yaml。

字段与默认值以 config.py 为唯一事实来源（pydantic model_fields 的声明顺序即
输出顺序）；每个字段的说明注释维护在本脚本的 COMMENTS 中。config.py 增删
字段或改默认值后重跑本脚本，示例配置即同步（注释缺失/多余会在控制台告警）。

用法（FlowDeck 目录下）：
    uv run python scripts/generate_config_example.py
"""

import sys
from typing import Any

import yaml

from flowdeck.config import Settings

TARGET = __file__.rsplit("\\scripts\\", 1)[0] + "\\flowdeck.config.example.yaml"

HEADER = """\
# FlowDeck 配置示例（复制为 flowdeck.config.yaml 使用）
# 本文件由 scripts/generate_config_example.py 自动生成，字段与默认值取自 config.py
# 所有字段均可被环境变量覆盖：FLOWDECK_数据库URL 等（见 config.py）
"""

# 每个字段的说明注释（生成在字段上方）
COMMENTS: dict[str, list[str]] = {
    "database_url": [
        "# SQLite 数据库（pipeline_runs / task_runs / job_overrides / notification_rules）",
    ],
    "allowed_origins": [
        "# 允许跨域来源（开发时 vite dev server 可加 http://localhost:5173）",
        "# 设置页「服务配置」可在线修改并存 DB（重启后生效）",
    ],
    "storage_dir": [
        "# 运行数据存储目录（运行日志 JSONL、任务输出 JSON；启动级配置，仅此处可改）",
    ],
    "retention_days": [
        "# 数据保留天数（自动清理过期 runs/日志/输出；0 = 不清理）",
        "# 设置页「数据管理」可在线修改并存 DB，优先级高于此处的 yaml/env 值",
    ],
    "expected_utc_offset": [
        "# 调度时区防漂移：服务器实际 UTC 偏移与该值不符时，启动日志与 /api/health 显式告警",
        "# 设置页「服务配置」可在线修改并存 DB，优先级高于此处的 yaml/env 值",
    ],
    "auth": [
        "# 可选 Basic Auth（不配置即不启用，开箱即用）",
        "# 设置页「服务配置」可在线启停并存 DB，优先级高于此处的 yaml/env 值",
    ],
    "notifications": [
        "# 通知规则（示例：失败事件推送到企业微信机器人；也可在 UI 中管理）",
    ],
    "datasources": [
        "# 数据库连接串表（名称 → pyodbc 连接串）：界面定义的 SQL/存储过程任务按名称引用",
        "# 凭证只在此处维护，任务定义（存 DB）只保存名称",
    ],
}

# 可选复杂字段：附带的注释掉示例块
SAMPLES: dict[str, list[str]] = {
    "auth": [
        "# auth:",
        "#   username: admin",
        "#   password: secret",
    ],
    "notifications": [
        "# notifications:",
        "#   - name: 失败告警",
        "#     events: [failed]",
        '#     pipeline_pattern: ".*"',
        "#     webhook_url: https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=xxx",
        "#     template: wecom_markdown",
    ],
    "datasources": [
        "# datasources:",
        '#   报表库: "DRIVER={ODBC Driver 17 for SQL Server};SERVER=192.168.x.x;DATABASE=Report;UID=user;PWD=password;Connection Timeout=30"',
    ],
}


def dump_block(name: str, value: Any) -> str:
    """yaml 序列化单字段，续行统一缩进 2 空格（与既有示例风格一致）。"""
    block = yaml.safe_dump(
        {name: value}, allow_unicode=True, default_flow_style=False, sort_keys=False
    ).rstrip("\n")
    head, *rest = block.split("\n")
    return "\n".join([head] + ["  " + line for line in rest])


def main() -> int:
    fields = Settings.model_fields

    unknown = [n for n in COMMENTS if n not in fields]
    missing = [n for n in fields if n not in COMMENTS]
    for name in unknown:
        print(f"警告：COMMENTS 里的字段 {name!r} 已不在 Settings 中，请清理", file=sys.stderr)
    for name in missing:
        print(f"警告：字段 {name!r} 缺少说明注释，输出将不带注释", file=sys.stderr)

    blocks: list[str] = []
    for name, field in fields.items():
        block = list(COMMENTS.get(name, []))
        default = field.get_default(call_default_factory=True)

        if default is None and name in SAMPLES:
            # 可选对象（如 auth）：不输出实际键，仅给注释示例
            block.extend(SAMPLES[name])
        else:
            if name in SAMPLES:
                block.extend(SAMPLES[name])
            block.append(dump_block(name, default))
        blocks.append("\n".join(block))

    with open(TARGET, "w", encoding="utf-8") as f:
        f.write("\n\n".join([HEADER.rstrip("\n")] + blocks) + "\n")
    print(f"已生成 {TARGET}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
