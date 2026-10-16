import re


def prettify_name(name: str) -> str:
    """把下划线替换为空格，美化名称（参考 plombery）。"""
    return re.sub(r"_+", " ", name).strip()


def get_job_id(pipeline_id: str, trigger_id: str) -> str:
    """生成 APScheduler 的 Job ID，用于反查关联的 pipeline 与 trigger。"""
    return f"{pipeline_id}__{trigger_id}"
