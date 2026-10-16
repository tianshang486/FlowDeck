"""SQLAlchemy 基础设施：Base、惰性 Engine 单例、SessionLocal 与 get_db 依赖。"""

from pathlib import Path
from typing import Iterator, Optional

from sqlalchemy import create_engine
from sqlalchemy.engine import Engine
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from flowdeck.config import settings


class Base(DeclarativeBase):
    pass


_engine: Optional[Engine] = None
_session_local: Optional[sessionmaker] = None

# SessionLocal（sessionmaker 单例）：为保持 Engine 惰性创建，
# 通过模块级 __getattr__ 在首次访问时才生成，之后即成为本模块的普通属性，
# `from flowdeck.database.base import SessionLocal` 可直接使用。


def _ensure_sqlite_parent_dir(url: str) -> None:
    """sqlite 使用相对路径时，确保数据库文件的父目录存在。"""
    if url.startswith("sqlite:////"):
        # 绝对路径，目录由使用者自己保证
        return

    if url.startswith("sqlite:///"):
        db_path = url[len("sqlite:///"):]
    elif url.startswith("sqlite+pysqlite:///"):
        db_path = url[len("sqlite+pysqlite:///"):]
    else:
        return

    if db_path and db_path != ":memory:":
        Path(db_path).parent.mkdir(parents=True, exist_ok=True)


def get_engine() -> Engine:
    """惰性创建并复用全局 Engine 单例。"""
    global _engine

    if _engine is None:
        url = settings.database_url
        connect_args = {}

        if url.startswith("sqlite"):
            # FastAPI 多线程共享同一 sqlite 连接需要关闭同线程校验
            connect_args["check_same_thread"] = False

        _ensure_sqlite_parent_dir(url)
        _engine = create_engine(url, connect_args=connect_args)

    return _engine


def get_session_local() -> sessionmaker:
    """惰性创建 SessionLocal（绑定全局 Engine）。"""
    global _session_local

    if _session_local is None:
        _session_local = sessionmaker(
            bind=get_engine(),
            autocommit=False,
            autoflush=False,
            expire_on_commit=False,
        )

    return _session_local


def __getattr__(name: str):
    if name == "SessionLocal":
        session_local = get_session_local()
        # 物化为模块普通属性，后续访问不再经过 __getattr__
        globals()["SessionLocal"] = session_local
        return session_local

    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def get_db() -> Iterator[Session]:
    """FastAPI 依赖：每个请求一个 Session，请求结束关闭。"""
    db = get_session_local()()
    try:
        yield db
    finally:
        db.close()
