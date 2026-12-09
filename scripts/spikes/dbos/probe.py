"""Run a DBOS crash/upgrade probe against a fresh, socket-only PostgreSQL instance."""

from __future__ import annotations

import argparse
import json
import os
import sqlite3
import subprocess
import sys
import time
from collections.abc import Callable, Generator
from contextlib import closing, contextmanager
from datetime import datetime
from importlib.metadata import version
from pathlib import Path
from tempfile import TemporaryDirectory

import psycopg
from dbos import DBOS, DBOSClient, DBOSConfig, WorkflowSerializationFormat

APP = "denkzeug-runtime-spike"
QUEUE = "probe-queue"
RUN = "crash-probe"
SCHEDULE = "paused-weekly-probe"


def effect_count(ledger: Path, name: str, *, write: bool = False) -> int:
    # A different database stands in for an API that commits independently of DBOS.
    with closing(sqlite3.connect(ledger)) as db, db:
        if write:
            db.execute("INSERT INTO effects (name) VALUES (?)", (name,))
        return int(db.execute("SELECT count(*) FROM effects WHERE name = ?", (name,)).fetchone()[0])


def worker(directory: Path, revision: str, executor: str) -> None:
    ledger = directory / "effects.sqlite"

    @DBOS.step(name="checkpointed")
    def checkpointed() -> str:
        effect_count(ledger, "checkpointed", write=True)
        return "saved"

    @DBOS.step(name="external-effect")
    def external_effect() -> int:
        attempt = effect_count(ledger, "external-effect", write=True)
        if attempt == 1:
            # First attempt commits independently, then blocks before DBOS can checkpoint it.
            time.sleep(120)
        return attempt

    @DBOS.step(name="new-revision-only")
    def changed() -> str:
        return "new"

    @DBOS.workflow(name="probe", serialization_type=WorkflowSerializationFormat.PORTABLE)
    def probe(mode: str) -> dict[str, str | int]:
        if revision == "r2":
            return {"revision": revision, "first": changed(), "attempt": 0}
        first = checkpointed()
        return {"revision": revision, "first": first, "attempt": external_effect() if mode == "crash" else 0}

    @DBOS.workflow(name="scheduled-probe", serialization_type=WorkflowSerializationFormat.PORTABLE)
    def scheduled_probe(scheduled_at: datetime, context: dict[str, bool]) -> dict[str, bool]:
        return context

    config: DBOSConfig = {
        "name": APP,
        "system_database_url": os.environ["SPIKE_PRIVATE_SOCKET_DSN"],
        "application_version": revision,
        "executor_id": executor,
    }
    config["run_migrations"] = os.environ.get("SPIKE_INITIALIZE_SCHEMA") == "1"
    DBOS(config=config)
    DBOS.launch()
    DBOS.register_queue(QUEUE)
    (directory / f"ready-{revision}-{executor}-{version('dbos')}").touch()
    try:
        while True:
            time.sleep(1)
    finally:
        DBOS.destroy()


def wait_for[T](fn: Callable[[], T], description: str, *, timeout: float = 20) -> T:
    until = time.monotonic() + timeout
    while time.monotonic() < until:
        value = fn()
        if value:
            return value
        time.sleep(0.1)
    raise TimeoutError(description)


@contextmanager
def process(
    python: str, sdk: str, directory: Path, revision: str, executor: str, *, initialize: bool = False
) -> Generator[subprocess.Popen[bytes]]:
    label = f"{revision}-{executor}-{sdk}"
    ready = directory / f"ready-{label}"
    with (directory / f"{label}.log").open("w+") as log:
        cmd = [python, str(Path(__file__).resolve()), "--worker", str(directory), revision, executor]
        env = {**os.environ, "SPIKE_INITIALIZE_SCHEMA": "1" if initialize else "0"}
        with subprocess.Popen(cmd, env=env, stdout=log, stderr=subprocess.STDOUT) as child:  # noqa: S603 - local probe
            try:

                def started() -> bool:
                    if child.poll() is not None:
                        raise RuntimeError(f"{label} exited with {child.returncode}")
                    return ready.exists()

                wait_for(started, f"worker {label} not ready")
                yield child
            except Exception:
                log.seek(0)
                print(log.read()[-12000:], file=sys.stderr)
                raise
            finally:
                if child.poll() is None:
                    child.terminate()
                    try:
                        child.wait(timeout=5)
                    except subprocess.TimeoutExpired:
                        child.kill()
                        child.wait(timeout=5)


@contextmanager
def closing_client(dsn: str) -> Generator[DBOSClient]:
    client = DBOSClient(system_database_url=dsn, application_name=APP)
    try:
        yield client
    finally:
        client.destroy()


def database_version(dsn: str) -> tuple[str, int]:
    # Read-only diagnostics; don't couple any workflow logic to internal DBOS tables.
    with psycopg.connect(dsn) as conn:
        server = conn.execute("SHOW server_version").fetchone()
        schema = conn.execute("SELECT version FROM dbos.dbos_migrations").fetchone()
    assert server is not None and schema is not None
    return str(server[0]), int(schema[0])


def investigate(old_python: str) -> dict[str, object]:
    from pgserver import get_server

    new_sdk = version("dbos")
    old_sdk = "3.6.0"
    assert new_sdk == "3.7.0"
    with TemporaryDirectory(prefix="dz-dbos-") as tmp:
        directory = Path(tmp)
        ledger = directory / "effects.sqlite"
        with closing(sqlite3.connect(ledger)) as conn, conn:
            conn.execute("CREATE TABLE effects (name TEXT NOT NULL)")
        with get_server(directory / "pg", cleanup_mode="delete") as pg:
            dsn = pg.get_uri("postgres")
            sdk_dsn = dsn.replace("postgresql://", "postgresql+psycopg://", 1)
            os.environ["SPIKE_PRIVATE_SOCKET_DSN"] = sdk_dsn
            with (
                process(old_python, old_sdk, directory, "r1", "single", initialize=True) as first,
                closing_client(sdk_dsn) as client,
            ):
                postgres_version, schema_before = database_version(dsn)
                handle = client.enqueue(
                    {
                        "workflow_name": "probe",
                        "queue_name": QUEUE,
                        "workflow_id": RUN,
                        "app_version": "r1",
                        "serialization_type": WorkflowSerializationFormat.PORTABLE,
                    },
                    "crash",
                )
                wait_for(lambda: effect_count(ledger, "external-effect"), "external effect not committed")
                steps = client.list_workflow_steps(RUN)
                assert any(
                    step["function_name"] == "checkpointed" and step["output"] == "saved" for step in steps
                )
                client.create_schedule(
                    schedule_name=SCHEDULE,
                    workflow_name="scheduled-probe",
                    schedule="0 4 * * 4",
                    context={"fixture": True},
                    cron_timezone="Europe/Zurich",
                    queue_name=QUEUE,
                )
                client.pause_schedule(SCHEDULE)
                first.kill()
                assert first.wait(timeout=5) == -9
            with closing_client(sdk_dsn) as client:
                handle = client.retrieve_workflow(RUN)
                DBOS.migrate(sdk_dsn)
                _, schema_after = database_version(dsn)
                assert schema_after > schema_before
                # Same code but different executor identity: live capacity is not automatic failover.
                with process(sys.executable, new_sdk, directory, "r1", "different"):
                    other = client.enqueue(
                        {
                            "workflow_name": "probe",
                            "queue_name": QUEUE,
                            "workflow_id": "different-executor",
                            "app_version": "r1",
                        },
                        "normal",
                    )
                    wait_for(
                        lambda: other.get_status().status == "SUCCESS", "replacement did not run new work"
                    )
                    stranded_status = handle.get_status().status
                    assert stranded_status == "PENDING"
                    assert effect_count(ledger, "external-effect") == 1
                with process(sys.executable, new_sdk, directory, "r2", "single"):
                    fresh = client.enqueue(
                        {
                            "workflow_name": "probe",
                            "queue_name": QUEUE,
                            "workflow_id": "new-revision",
                            "app_version": "r2",
                        },
                        "normal",
                    )
                    wait_for(lambda: fresh.get_status().status == "SUCCESS", "r2 did not run fresh work")
                    assert fresh.get_result() == {"revision": "r2", "first": "new", "attempt": 0}
                    wrong_revision_status = handle.get_status().status
                    assert wrong_revision_status == "PENDING"
                before_recovery = effect_count(ledger, "checkpointed")
                with process(sys.executable, new_sdk, directory, "r1", "single"):
                    wait_for(lambda: handle.get_status().status == "SUCCESS", "original run did not recover")
                    recovered = handle.get_result()
                    assert recovered == {"revision": "r1", "first": "saved", "attempt": 2}
                    after_recovery = effect_count(ledger, "checkpointed")
                    assert before_recovery == after_recovery
                    assert effect_count(ledger, "external-effect") == 2
                    schedule = client.get_schedule(SCHEDULE)
                    assert schedule is not None and schedule["status"] == "PAUSED"
                    assert schedule["cron_timezone"] == "Europe/Zurich"
                    assert schedule["context"] == {"fixture": True}
                # One narrow rollback check: old SDK on the advanced schema, not a schema downgrade.
                with process(old_python, old_sdk, directory, "r1", "rollback-check"):
                    rolled_back = client.enqueue(
                        {
                            "workflow_name": "probe",
                            "queue_name": QUEUE,
                            "workflow_id": "rollback-check",
                            "app_version": "r1",
                        },
                        "normal",
                    )
                    wait_for(
                        lambda: rolled_back.get_status().status == "SUCCESS", "old SDK failed on new schema"
                    )
                    assert rolled_back.get_result() == {"revision": "r1", "first": "saved", "attempt": 0}
                assert database_version(dsn)[1] == schema_after
            return {
                "postgres": postgres_version,
                "dbos_upgrade": f"{old_sdk} -> {new_sdk}",
                "dbos_schema_versions": [schema_before, schema_after],
                "different_executor_original_status": stranded_status,
                "new_revision_original_status": wrong_revision_status,
                "original_revision_same_executor_result": recovered,
                "completed_step_calls_before_after_recovery": [before_recovery, after_recovery],
                "external_effect_calls": 2,
                "paused_schedule_timezone_and_context_preserved": True,
                "old_sdk_process_completed_fresh_run_on_new_schema": True,
            }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--old-python", help="Path to Python with DBOS 3.6.0")
    parser.add_argument("--worker", nargs=3, help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.worker:
        directory, revision, executor = args.worker
        worker(Path(directory), revision, executor)
    elif args.old_python:
        print(json.dumps(investigate(str(Path(args.old_python).absolute())), indent=2))
    else:
        parser.error("--old-python is required")


if __name__ == "__main__":
    main()
