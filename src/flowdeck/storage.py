"""基于 settings.storage_dir 的运行产物文件存储（日志 JSONL / 任务输出 JSON）。"""

import json
import shutil
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, Optional

from flowdeck.config import settings


def _base_dir() -> Path:
    return Path(settings.storage_dir)


def _validate_path(path: Path) -> Path:
    """确保路径不会逃逸出存储目录（防目录穿越，如 task_id 带路径分隔符）。"""
    base = _base_dir().resolve()
    resolved = path.resolve()

    if resolved != base and base not in resolved.parents:
        raise ValueError(f"非法的存储路径: {path}")

    return path


def ensure_dirs() -> None:
    """创建存储目录骨架（logs/ 与 data/）。"""
    _base_dir().joinpath("logs").mkdir(parents=True, exist_ok=True)
    _base_dir().joinpath("data").mkdir(parents=True, exist_ok=True)


def get_logs_filename(run_id: int) -> Path:
    """run 的日志文件路径：{storage_dir}/logs/run_{id}.jsonl（确保父目录存在）。"""
    path = _base_dir() / "logs" / f"run_{run_id}.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    return path


def get_data_dir(run_id: int) -> Path:
    """run 的数据目录：{storage_dir}/data/run_{id}。"""
    return _base_dir() / "data" / f"run_{run_id}"


def _task_data_file(run_id: int, task_id: str) -> Path:
    # task id 是标识符（函数名），不允许携带路径成分，防止越出本 run 的数据目录
    if not task_id or Path(task_id).name != task_id:
        raise ValueError(f"非法的 task id: {task_id!r}")

    return _validate_path(get_data_dir(run_id) / f"{task_id}.json")


def write_task_data(run_id: int, task_id: str, data: Any) -> Path:
    """任务输出以 JSON 落盘，返回文件路径。"""
    path = _task_data_file(run_id, task_id)
    path.parent.mkdir(parents=True, exist_ok=True)

    with path.open(mode="w", encoding="utf-8") as f:
        json.dump(data, f, default=str, ensure_ascii=False)

    return path


def read_task_data(run_id: int, task_id: str) -> Optional[Any]:
    """读取任务输出 JSON，文件不存在时返回 None。"""
    path = _task_data_file(run_id, task_id)

    if not path.is_file():
        return None

    with path.open(mode="r", encoding="utf-8") as f:
        return json.load(f)


def has_task_data(run_id: int, task_id: str) -> bool:
    """任务输出文件是否存在（断点续跑前校验上游产物可用）。"""
    return _task_data_file(run_id, task_id).is_file()


def delete_run_artifacts(run_id: int) -> None:
    """删除单个 run 的全部文件产物（日志文件 + 数据目录）。"""
    get_logs_filename(run_id).unlink(missing_ok=True)

    data_dir = get_data_dir(run_id)
    if data_dir.is_dir():
        shutil.rmtree(data_dir)


def cleanup_files_before(cutoff: datetime) -> int:
    """清理 mtime 早于 cutoff 的过期 run 产物，返回清理数量。

    - 日志文件：按文件 mtime 判断；
    - run 数据目录：按目录 mtime（最后一次写入任务输出的时间）判断。
    """
    removed = 0
    base = _base_dir()

    logs_dir = base / "logs"
    if logs_dir.is_dir():
        for file in logs_dir.glob("run_*.jsonl"):
            if datetime.fromtimestamp(file.stat().st_mtime) < cutoff:
                file.unlink()
                removed += 1

    data_dir = base / "data"
    if data_dir.is_dir():
        for run_dir in data_dir.iterdir():
            if run_dir.is_dir() and run_dir.name.startswith("run_"):
                if datetime.fromtimestamp(run_dir.stat().st_mtime) < cutoff:
                    shutil.rmtree(run_dir)
                    removed += 1

    return removed


def _dir_stats(path: Path) -> Dict[str, int]:
    """递归统计目录占用的字节数与文件数；目录不存在返回全零。"""
    total_bytes = 0
    total_files = 0

    if path.is_dir():
        for file in path.rglob("*"):
            if file.is_file():
                try:
                    total_bytes += file.stat().st_size
                    total_files += 1
                except OSError:
                    continue

    return {"bytes": total_bytes, "files": total_files}


def get_storage_stats() -> Dict[str, Dict[str, int]]:
    """logs/ 与 data/ 目录的占用统计（字节 + 文件数），设置页数据管理用。"""
    base = _base_dir()
    logs = _dir_stats(base / "logs")
    data = _dir_stats(base / "data")
    return {
        "logs": logs,
        "data": data,
        "total": {
            "bytes": logs["bytes"] + data["bytes"],
            "files": logs["files"] + data["files"],
        },
    }
