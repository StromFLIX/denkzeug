"""Process-local execution fence for the single backend process.

The backup coordinator owns the durable job state and must restore the fence
before starting background reconciliation on boot. No admission method waits:
checking state and acquiring a lease is atomic on the backend event loop.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Generator
from contextlib import contextmanager
from contextvars import ContextVar
from functools import wraps
from typing import Any

from fastapi import HTTPException

_owner: str | None = None
_sealed = False
_roots: set[object] = set()
_active: set[object] = set()
_root_lease: ContextVar[tuple[asyncio.Task[Any] | None, object] | None] = ContextVar(
    "backup_root_lease", default=None
)


def begin(job_id: str) -> None:
    """Reject new roots while allowing already-started workflows to finish."""
    global _owner
    if _owner is not None and _owner != job_id:
        raise RuntimeError("Another backup owns the execution fence")
    _owner = job_id


def seal(job_id: str) -> None:
    """After Temporal drains, prevent even workflow callbacks from starting."""
    global _sealed
    if _owner != job_id:
        raise RuntimeError("Backup does not own the execution fence")
    _sealed = True


def release(job_id: str) -> None:
    """Release only this job's fence. The coordinator then resumes chat queues."""
    global _owner, _sealed
    if _owner == job_id:
        _owner = None
        _sealed = False


def blocked(*, continuation: bool = False) -> bool:
    return _owner is not None and (_sealed or not continuation)


def require_open(*, continuation: bool = False) -> None:
    if blocked(continuation=continuation) and not _has_root_lease():
        raise HTTPException(
            503, "Execution is paused for backup; retry shortly.", headers={"Retry-After": "5"}
        )


def _has_root_lease() -> bool:
    entry = _root_lease.get()
    # Inline suboperations of an already-admitted root may finish. A spawned
    # task inherits contextvars, but must never inherit this permission.
    return bool(entry and entry[1] in _roots and entry[0] is asyncio.current_task())


@contextmanager
def lease(*, continuation: bool = False) -> Generator[None]:
    if _has_root_lease():
        yield
        return
    require_open(continuation=continuation)
    token = object()
    _active.add(token)
    reset = None
    if not continuation:
        _roots.add(token)
        reset = _root_lease.set((asyncio.current_task(), token))
    try:
        yield
    finally:
        if reset is not None:
            _root_lease.reset(reset)
            _roots.remove(token)
        _active.remove(token)


def _guard[**P, T](function: Callable[P, Awaitable[T]], *, continuation: bool) -> Callable[P, Awaitable[T]]:
    @wraps(function)
    async def guarded(*args: P.args, **kwargs: P.kwargs) -> T:
        with lease(continuation=continuation):
            return await function(*args, **kwargs)

    return guarded


def admitted[**P, T](function: Callable[P, Awaitable[T]]) -> Callable[P, Awaitable[T]]:
    """Fence an async root operation, including its awaited side effects."""
    return _guard(function, continuation=False)


def workflow_callback[**P, T](function: Callable[P, Awaitable[T]]) -> Callable[P, Awaitable[T]]:
    """Track a callback that is needed while an existing workflow drains."""
    return _guard(function, continuation=True)


async def wait_open(*, continuation: bool = False) -> None:
    """Park durable background work instead of failing it during a backup."""
    while blocked(continuation=continuation):
        await asyncio.sleep(0.25)


async def wait_roots() -> None:
    """Finish pending schedule changes and manual starts before pausing Temporal."""
    while _roots:
        await asyncio.sleep(0.05)


async def wait_idle() -> None:
    """Wait without cancelling the work being drained; caller sets the deadline."""
    while _active:
        await asyncio.sleep(0.05)


def track_task(task: asyncio.Task[Any]) -> None:
    """Track from spawn, not first execution, and include cancellation recovery."""
    token = object()
    _active.add(token)
    task.add_done_callback(lambda _: _active.discard(token))


async def wait_for_agents() -> None:
    """Before capture, verify there are no remote/local agents still writing.

    A runner with no ID is a browser prompt that has not reached a CLI. It
    remains parked; CLI poll cannot claim it while the fence is closed.
    """
    from .clients import broker
    from .db import db

    while True:
        await wait_idle()
        if (
            not await broker.chat_agents()
            and not db.one(
                "SELECT 1 FROM chat_turns t JOIN cli_turns c ON c.turn_id=t.id "
                "WHERE t.state='running' AND c.runner_id IS NOT NULL LIMIT 1"
            )
            and not _active
        ):
            return
        await asyncio.sleep(0.5)
