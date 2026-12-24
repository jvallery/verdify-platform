"""A limit on a database call that also holds on a dead connection.

``asyncio.timeout`` around ``pool.acquire()`` is none: on the way out asyncpg first waits until the server has cancelled
the query, and a server that is gone never answers.
"""

import asyncio
from collections.abc import Coroutine
from typing import Any

_left_behind: set[asyncio.Task] = set()


def _forget(task: asyncio.Task) -> None:
    _left_behind.discard(task)
    if not task.cancelled():
        task.exception()


async def within[T](seconds: float, call: Coroutine[Any, Any, T]) -> T:
    """The call's result, or TimeoutError after ``seconds``. The call is then cancelled and ends on its own."""
    task = asyncio.create_task(call)
    try:
        done, _ = await asyncio.wait({task}, timeout=seconds)
        if done:
            return task.result()
    except asyncio.CancelledError:
        task.cancel()
        raise
    finally:
        if not task.done():
            _left_behind.add(task)
            task.add_done_callback(_forget)
            task.cancel()
    raise TimeoutError(f"no answer from the database in {seconds:g} s")
