#!/usr/bin/env python3
"""Fire-and-forget tasks that log failures instead of dropping them.

asyncio only warns "exception was never retrieved" if the done callback
never calls Task.exception(). Heartbeat, daily report, and cache sync
must surface that error in the bot log.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Optional, Set

logger = logging.getLogger(__name__)


def attach_logged_task(
    tasks: Set[asyncio.Task],
    coro,
    *,
    limit: int = 50,
) -> Optional[asyncio.Task]:
    """Schedule ``coro`` and log its exception on completion.

    Returns None when the registry is full (the coroutine is closed).
    """
    if len(tasks) >= limit:
        logger.warning("Background task limit (%s) reached — skipping new task", limit)
        close = getattr(coro, "close", None)
        if callable(close):
            close()
        return None

    task = asyncio.create_task(coro, name=_coro_name(coro))
    tasks.add(task)
    task.add_done_callback(lambda done: _on_done(tasks, done))
    return task


def _on_done(tasks: Set[asyncio.Task], task: asyncio.Task) -> None:
    tasks.discard(task)
    if task.cancelled():
        return
    exc = task.exception()
    if exc is None:
        return
    logger.error(
        "Background task %s failed: %s",
        task.get_name(),
        exc,
        exc_info=exc,
    )


def _coro_name(coro) -> str:
    code = getattr(coro, "cr_code", None)
    if code is None:
        return "background"
    return getattr(code, "co_qualname", None) or getattr(code, "co_name", None) or "background"
