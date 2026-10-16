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
):
    """把函数包装为 FlowDeck 任务（兼容 plombery 的 ``@task`` 用法）。

    既支持裸用 ``@task``，也支持 ``@task(id=..., name=...)`` 覆盖
    默认从函数生成的 id/name；id/name/description 从函数自动生成
    （id=函数名，description=docstring，name=prettify_name(id).title()）。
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
        )

        return task_instance

    if func is None:
        # 用法：@task(id=..., name=...)
        return _wrap

    # 用法：裸 @task
    return _wrap(func)
