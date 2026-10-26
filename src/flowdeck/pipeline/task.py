import asyncio
import functools
from typing import Any, Callable, Optional, Union

from pydantic import BaseModel, Field, model_validator

from ._utils import prettify_name
from .context import task_context


class Task(BaseModel):
    id: str
    run: Callable = Field(
        exclude=True,
    )
    name: Optional[str]
    description: Optional[str] = None
    # FlowDeck 新增：失败自动重试。retries=额外重试次数（总尝试 = retries+1，
    # 默认 0 不重试，按需配置），retry_delay=每次重试前的等待秒数
    # （固定间隔）；仅对普通异常生效，pipeline 超时取消（CancelledError）不重试。
    retries: int = Field(default=0, ge=0)
    retry_delay: float = Field(default=0.0, ge=0)
    # FlowDeck 新增：任务级超时（秒）。None = 不限制（默认）；
    # 超过时限任务按失败处理（可重试），与 pipeline 级总超时相互独立。
    timeout_seconds: Optional[float] = Field(default=None, gt=0)

    @model_validator(mode="before")
    @classmethod
    def generate_default_name(cls, data: Any) -> Any:
        if isinstance(data, dict):
            if not data.get("name", None):
                data["name"] = prettify_name(data["id"]).title()

        return data


def task(
    func: Optional[Union[Callable, functools.partial]] = None,
    *,
    id: Optional[str] = None,
    name: Optional[str] = None,
    retries: int = 0,
    retry_delay: float = 0.0,
    timeout_seconds: Optional[float] = None,
):
    """把函数包装为 FlowDeck 任务（兼容 plombery 的 ``@task`` 用法）。

    既支持裸用 ``@task``，也支持 ``@task(id=..., name=...)`` 覆盖
    默认从函数生成的 id/name；id/name/description 从函数自动生成
    （id=函数名，description=docstring，name=prettify_name(id).title()）。

    FlowDeck 扩展：``retries``/``retry_delay`` 配置失败自动重试，
    如 ``@task(retries=3, retry_delay=5)`` 表示失败后最多再试 3 次、
    每次间隔 5 秒；retries 默认 0（不重试），要重试自行配置；
    全部尝试仍失败才算任务失败。

    ``timeout_seconds`` 配置任务级超时（秒），默认 None 不限制；
    超时按任务失败处理（可重试）。
    """

    def _wrap(func: Union[Callable, functools.partial]) -> Task:
        if isinstance(func, functools.partial):
            func_id = id or func.func.__name__
            description = func.func.__doc__
            is_coroutine = asyncio.iscoroutinefunction(func.func)
        else:
            func_id = id or func.__name__
            description = func.__doc__
            is_coroutine = asyncio.iscoroutinefunction(func)

        @functools.wraps(func)
        async def wrapper_decorator(*args, **kwargs):
            token = task_context.set(task_instance)

            try:
                if is_coroutine:
                    value = await func(*args, **kwargs)
                else:
                    # 同步函数放到线程里运行，保证 contextvars 传播
                    # （修复与 plombery issue #153 相同的问题）
                    value = await asyncio.to_thread(func, *args, **kwargs)
            finally:
                task_context.reset(token)

            return value

        task_instance = Task(
            id=func_id,
            name=name,
            run=wrapper_decorator,
            description=description,
            retries=retries,
            retry_delay=retry_delay,
            timeout_seconds=timeout_seconds,
        )

        return task_instance

    if func is None:
        # 用法：@task(id=..., name=...)
        return _wrap

    # 用法：裸 @task
    return _wrap(func)
