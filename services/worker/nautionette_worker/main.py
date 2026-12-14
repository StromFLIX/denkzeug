"""The Temporal worker.

At least one is always running: if nothing is listening, triggers pile up with
nothing to pick them up. A restart drains in-flight activities instead of
killing them.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import signal
import sys
import tempfile
from datetime import timedelta
from pathlib import Path
from typing import Any

import httpx
from nautionette.telemetry import configure, flush, install_log_context, temporal_interceptors
from nautionette.workflow_authority import guarded_queue
from temporalio.client import Client
from temporalio.worker import UnsandboxedWorkflowRunner, Worker

from . import health
from .activities import ALL as ACTIVITIES
from .loader import install_dependencies, load_workflows
from .workflow_admission import InputAdmission, authorize_inputs

logging.basicConfig(level=logging.INFO, format="%(asctime)s worker %(levelname)s %(message)s")
install_log_context()
log = logging.getLogger("worker")

TEMPORAL_ADDRESS = os.environ.get("TEMPORAL_ADDRESS", "temporal:7233")
TEMPORAL_NAMESPACE = os.environ.get("TEMPORAL_NAMESPACE", "default")
TASK_QUEUE = os.environ.get("TEMPORAL_TASK_QUEUE", "nautionette")
WORKFLOWS_DIR = os.environ.get("WORKFLOWS_DIR", "/workflows")
BACKEND_URL = os.environ.get("BACKEND_URL", "http://backend:8080").rstrip("/")
INTERNAL_TOKEN = os.environ.get("INTERNAL_TOKEN", "").strip()
GRACE_SECONDS = int(os.environ.get("WORKER_GRACE_SECONDS", "50"))

# Filled in before the event loop starts; a file with a broken header is reported,
# never imported.
BAD_HEADERS: dict[str, str] = {}


async def announce(report: list[dict[str, Any]]) -> None:
    headers = {"X-Internal-Token": INTERNAL_TOKEN} if INTERNAL_TOKEN else {}
    body = {
        "scope": "worker",
        "kind": "worker.loaded",
        "payload": {
            "task_queue": TASK_QUEUE,
            "files": report,
            "loaded": sum(len(item["workflows"]) for item in report),
            "failed": [item["file"] for item in report if item["error"]],
        },
    }
    with contextlib.suppress(Exception):
        async with httpx.AsyncClient(timeout=10) as client:
            await client.post(f"{BACKEND_URL}/internal/events", json=body, headers=headers)


async def connect_with_retry() -> Client:
    delay = 1.0
    while True:
        try:
            return await Client.connect(
                TEMPORAL_ADDRESS, namespace=TEMPORAL_NAMESPACE, interceptors=temporal_interceptors()
            )
        except Exception as exc:  # noqa: BLE001 - Temporal may still be starting
            log.warning("temporal not ready (%s), retrying in %.0fs", exc, delay)
            await asyncio.sleep(delay)
            delay = min(delay * 2, 15)


async def main() -> None:
    with tempfile.TemporaryDirectory(prefix="denkzeug-workflows-") as runtime:
        await run_worker(Path(runtime))


async def run_worker(runtime: Path) -> None:
    configure("nautionette-worker")
    health.clear()
    client = await connect_with_retry()
    loaded_sources = health.sources(WORKFLOWS_DIR)
    activities = [*ACTIVITIES, authorize_inputs]
    references: dict[str, dict[str, str]] = {}
    workflows, report = load_workflows(
        WORKFLOWS_DIR, BAD_HEADERS, runtime=runtime, activities=activities, references=references
    )
    log.info(
        "starting worker on %s with %d workflow(s) and %d activities",
        TASK_QUEUE,
        len(workflows),
        len(activities),
    )
    await announce(report)

    def make_worker(queue: str, *, guarded: bool = False) -> Worker:
        return Worker(
            client,
            task_queue=queue,
            workflows=workflows,
            activities=activities,
            interceptors=[InputAdmission(references, guarded=guarded)],
            # Workflow files are user code loaded at runtime; the sandbox cannot see them.
            workflow_runner=UnsandboxedWorkflowRunner(),
            # Report authored code failures instead of retrying the workflow task forever.
            workflow_failure_exception_types=[Exception],
            graceful_shutdown_timeout=timedelta(seconds=GRACE_SECONDS),
            max_concurrent_activities=8,
        )

    worker = make_worker(TASK_QUEUE)
    guarded_worker = make_worker(guarded_queue(TASK_QUEUE), guarded=True)

    stopping = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        with contextlib.suppress(NotImplementedError):
            loop.add_signal_handler(sig, stopping.set)

    try:
        async with worker, guarded_worker, asyncio.TaskGroup() as tasks:
            tasks.create_task(health.maintain(stopping, report, loaded_sources))
            await stopping.wait()
            health.clear()
            log.info("shutdown requested, draining for up to %ss", GRACE_SECONDS)
    finally:
        health.clear()
        await asyncio.to_thread(flush)


if __name__ == "__main__":
    health.clear()
    # Dependencies first, then a clean interpreter: a package that appears part way
    # through a process does not import reliably.
    installed, BAD_HEADERS = install_dependencies(WORKFLOWS_DIR)
    if installed:
        log.info("dependencies installed, restarting into a clean interpreter")
        os.execv(sys.executable, [sys.executable, "-m", "nautionette_worker.main"])  # noqa: S606 - own interpreter
    asyncio.run(main())
