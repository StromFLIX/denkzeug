"""Process-shared write admission for backend requests and background operations.

This fences only participating writers. A deployment still needs an independent
capture fence for external writers (including remote work after a lost RPC reply).
"""

from __future__ import annotations

import asyncio
import os
import threading
from collections.abc import AsyncGenerator, Awaitable, Callable, Generator
from contextlib import AbstractContextManager, ExitStack, asynccontextmanager, contextmanager
from contextvars import ContextVar
from functools import wraps
from pathlib import Path

from anyio import CancelScope
from starlette.requests import Request
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from .backup_admission import BackupAdmission, BackupAdmissionClosed, BackupRecoveryRequired

UNAVAILABLE = (BackupAdmissionClosed, BackupRecoveryRequired)
DETAIL = {"code": "backup_write_unavailable", "message": "Writes are paused for backup. Retry shortly."}
RETRY_HEADERS = {"Retry-After": "5"}


def configured_admission() -> BackupAdmission | None:
    directory = os.environ.get("BACKUP_CONTROL_DIR")
    return BackupAdmission(Path(directory).absolute()) if directory else None


class _Lease:
    def __init__(self, admission: BackupAdmission) -> None:
        self.directory = admission.directory
        self.lease = admission.mutation()
        self.lock = threading.Lock()
        self.accepting = True
        self.users = 1

    def join(self) -> bool:
        with self.lock:
            if not self.accepting:
                return False
            self.users += 1
            return True

    def leave(self, *, root: bool = False) -> None:
        with self.lock:
            if root:
                self.accepting = False
            self.users -= 1
            if not self.users:
                self.lease.__exit__(None, None, None)


_current: ContextVar[_Lease | None] = ContextVar("backup_mutation_lease", default=None)


def detach_mutation() -> None:
    """Forget the caller's lease when constructing a detached task's context."""
    _current.set(None)


@contextmanager
def mutation(admission: BackupAdmission | None) -> Generator[Callable[[], None]]:
    """Cover an entire side effect, not only its DB writes or initial enqueue.

    An admitted operation may finish after the phase flips to read-only. Nested
    operations joining its lease pin the kernel lock until they leave, even if
    another thread/task owns them. Inheriting an expired context grants nothing.
    """
    if admission is None:
        yield lambda: None
        return
    current = _current.get()
    root = current is None or current.directory != admission.directory or not current.join()
    reset = None
    if root:
        current = _Lease(admission)
        try:
            current.lease.__enter__()
        except OSError as exc:
            raise BackupRecoveryRequired("Backup control is unavailable") from exc
        reset = _current.set(current)
    assert current is not None
    lease = current
    released = False

    def release() -> None:
        nonlocal released
        if not released:
            released = True
            lease.leave(root=root)

    try:
        yield release
    finally:
        if reset is not None:
            _current.reset(reset)
        release()


def write() -> AbstractContextManager[Callable[[], None]]:
    """Attempt a configured mutation lease; raises when writes are unavailable."""
    return mutation(configured_admission())


@asynccontextmanager
async def wait_to_write() -> AsyncGenerator[None]:
    """Park durable background work before starting it, without a live lease."""
    while True:
        with ExitStack() as stack:
            try:
                stack.enter_context(write())
            except UNAVAILABLE:
                pass
            else:
                yield
                return
        await asyncio.sleep(0.25)


def background_writer[**P, T](function: Callable[P, Awaitable[T]]) -> Callable[P, Awaitable[T]]:
    """Run one bounded (not looping) durable background operation under a lease."""

    @wraps(function)
    async def guarded(*args: P.args, **kwargs: P.kwargs) -> T:
        async with wait_to_write():
            return await function(*args, **kwargs)

    return guarded


@contextmanager
def optional_write(admission: BackupAdmission | None) -> Generator[bool]:
    """Best-effort audit/heartbeat only; does not swallow errors in the write."""
    with ExitStack() as stack:
        try:
            stack.enter_context(mutation(admission))
        except UNAVAILABLE:
            yield False
        else:
            yield True


# These are resolved route templates, not caller-controlled path comparisons.
_MUTATING_GET = frozenset(
    {
        "/api/triggers/{name}",
        "/api/projects/github-app/start",
        "/api/projects/github-app/callback",
        "/api/projects/github-app/installed",
        "/api/model-integrations/{provider}/oauth/{identifier}",
        "/api/mcp-oauth/login/{identifier}",
        "/api/mcp-oauth/web-callback",
    }
)
_READ_POST = frozenset(
    {
        "/api/chat-outputs/read",
        "/internal/runs/authorize-inputs",
        "/api/cli/v1/sessions/{chat_id}/turns/{turn_id}/outputs/read",
    }
)


def is_mutation(method: str, route: str) -> bool:
    # MCP is a multiplexer: its tools are independently routed back through this
    # middleware, with normal authorization. Transport/listing uses no write lease.
    if route == "/mcp/":
        return False
    if method in {"GET", "HEAD"}:
        return route in _MUTATING_GET
    return method != "OPTIONS" and not (method == "POST" and route in _READ_POST)


# This route persists/dispatches the turn before response start, then only
# observes persisted events. Holding its lease until the SSE subscriber exits
# would prevent capture when the requested turn is queued behind the fence.
_CHAT_TURN_STREAM = "/api/chats/{chat_id}/messages"


async def finish_on_cancel[T](task: asyncio.Task[T]) -> T:
    """Don't abandon a started operation and drop its lease on cancellation."""
    cancelled = False
    with CancelScope(shield=True):
        while True:
            try:
                result = await asyncio.shield(task)
            except asyncio.CancelledError:
                if task.cancelled():
                    raise
                cancelled = True
            else:
                if cancelled:
                    raise asyncio.CancelledError
                return result
    raise AssertionError("Cancellation shield exited unexpectedly")


class BackupWriteFenceMiddleware:
    """Install immediately inside AccountBoundaryMiddleware (after authorization)."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        admission = configured_admission()
        if admission is None or scope["type"] not in {"http", "websocket"}:
            return await self.app(scope, receive, send)
        route = scope.get("state", {}).get("api_route", "")
        response_started = False

        async def track_response(message: Message) -> None:
            nonlocal response_started
            if message["type"] == "http.response.start":
                response_started = True
            await send(message)

        try:
            if scope["type"] == "websocket":
                # Ticket validation remains in the actual socket handler. A live
                # speech/other socket holds a lease for its full lifetime.
                with mutation(admission):
                    return await self.app(scope, receive, send)
            if not is_mutation(scope["method"], route):
                return await self.app(scope, receive, track_response)
            if scope["method"] == "POST" and route == _CHAT_TURN_STREAM:
                return await self.chat_turn(scope, receive, track_response, admission)

            async def apply() -> None:
                await self.app(scope, receive, track_response)

            with mutation(admission):
                # Keep the lease through response streams, background callbacks,
                # and sync framework handlers even if the request task is cancelled.
                return await finish_on_cancel(asyncio.create_task(apply()))
        except UNAVAILABLE:
            if scope["type"] == "websocket":
                return await send({"type": "websocket.close", "code": 1013})
            if response_started:
                raise
            from .security import AccountBoundaryMiddleware

            return await AccountBoundaryMiddleware.reject(
                Request(scope), 503, DETAIL, receive, send, RETRY_HEADERS
            )

    async def chat_turn(self, scope: Scope, receive: Receive, send: Send, admission: BackupAdmission) -> None:
        response = asyncio.Event()

        async def apply() -> None:
            with mutation(admission) as release:

                async def stream_send(message: Message) -> None:
                    if message["type"] == "http.response.start":
                        release()
                        response.set()
                    await send(message)

                await self.app(scope, receive, stream_send)

        request = asyncio.create_task(apply())
        started = asyncio.create_task(response.wait())
        try:
            try:
                await asyncio.wait((request, started), return_when=asyncio.FIRST_COMPLETED)
            except asyncio.CancelledError:
                if not response.is_set():
                    # Read-only streaming should not keep a disconnected caller
                    # alive. Wait only until the actual write part is finished.
                    async def done_writing() -> None:
                        await asyncio.wait((request, started), return_when=asyncio.FIRST_COMPLETED)

                    await finish_on_cancel(asyncio.create_task(done_writing()))
                raise
            await request
        finally:
            started.cancel()
            if response.is_set() and not request.done():
                request.cancel()
            # Do not leave the read-only stream detached after cancellation.
            with CancelScope(shield=True):
                await asyncio.gather(started, request, return_exceptions=True)
