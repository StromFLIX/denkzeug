"""Run discovered Python tests with a rolling pytest-testmon baseline in CI."""

from __future__ import annotations

import os
import sqlite3
import subprocess
import sys
import time
from contextlib import closing
from pathlib import Path

from scripts.ci_changes import changed_paths_from_git

# These run in dedicated jobs/steps with external prerequisites or native services.
SPECIALIZED = (
    "tests/backend/test_output_maxio.py",
    "tests/backend/test_chat_search_model.py",
    "tests/backend/test_sqlite_migrations.py",
    "tests/backend/test_mcp_oauth_e2e.py",
    "tests/backend/test_mcp_http_oauth_e2e.py",
    "tests/test_temporal_upgrade.py",
    "tests/test_temporal_deployment.py",
    "tests/test_temporal_state.py",
)

# Important behaviors, subprocess boundaries, and checks of non-Python inputs.
ALWAYS = (
    "tests/backend/test_chat_restart_process.py",
    "tests/backend/test_temporal_schedules.py",
    "tests/test_ci_python_tests.py",
    "tests/test_readme.py",
    "tests/test_branding.py",
    "tests/test_rust_broker_staging.py",
)

SOURCE_ROOTS = (
    "libs/nautionette/src/",
    "services/backend/nautionette_backend/",
    "services/worker/nautionette_worker/",
    "services/workflow-mcp/nautionette_workflow_mcp/",
)


def requires_full(paths: list[str] | None) -> bool:
    """Select only for traced Python source and independent test modules."""
    if paths is None:
        return True
    for path in paths:
        file = Path(path)
        if file.suffix == ".md" and (path == "README.md" or path.startswith("docs/")):
            continue  # The documentation tests always run.
        is_test = path.startswith("tests/") and file.match("test_*.py")
        if (
            file.suffix == ".py"
            and file.name not in {"__init__.py", "db.py", "migrations.py", "app_schema.py"}
            and (path.startswith(SOURCE_ROOTS) or is_test)
        ):
            continue
        return True
    return False


def usable_baseline(database: Path) -> bool:
    if not database.is_file():
        return False
    try:
        with closing(sqlite3.connect(f"{database.resolve().as_uri()}?mode=ro", uri=True)) as connection:
            return (
                connection.execute("PRAGMA quick_check").fetchone() == ("ok",)
                and connection.execute("SELECT 1 FROM test LIMIT 1").fetchone() is not None
            )
    except sqlite3.Error:
        return False


def pytest_commands(paths: list[str] | None, *, full: bool) -> list[list[str]]:
    pytest = [sys.executable, "-m", "pytest", "-n", "auto", "--durations=10"]
    discovery = [*pytest, "--testmon", *(f"--ignore={path}" for path in SPECIALIZED)]
    if full:
        return [[*discovery, "--testmon-noselect", "tests"]]
    changed_tests = {
        path
        for path in paths or ()
        if path.startswith("tests/")
        and Path(path).match("test_*.py")
        and path not in SPECIALIZED
        and Path(path).is_file()
    }
    # Even explicitly named files can have tests deselected by testmon. Keep
    # these checks in a separate invocation with selection turned off. Preserve
    # their coverage in the impact pass: helpers in them may be used elsewhere.
    return [[*discovery, "tests"], [*pytest, "--no-testmon", *sorted(set(ALWAYS) | changed_tests)]]


def main() -> int:
    database = Path(os.environ["TESTMON_DATAFILE"])
    base_file = database.with_suffix(".sha")
    head = os.environ["GITHUB_SHA"]
    full = True
    paths = None
    if os.environ.get("CI_FULL_RUN") == "true":
        reason = "requested full CI"
    elif not base_file.is_file() or not usable_baseline(database):
        reason = "missing or unreadable coverage baseline"
    else:
        paths = changed_paths_from_git(base_file.read_text().strip(), head)
        full = requires_full(paths)
        reason = "shared or untracked inputs changed" if full else "coverage baseline available"

    mode = "full discovery" if full else "impact selection"
    print(f"Python tests: {mode} ({reason})", flush=True)
    base_file.unlink(missing_ok=True)
    if full:
        # Rebuild from scratch so stale test records cannot survive a full run.
        for path in database.parent.glob(f"{database.name}*"):
            path.unlink()
    start = time.monotonic()
    status = 0
    for command in pytest_commands(paths, full=full):
        result = subprocess.run(command, check=False)  # noqa: S603 - fixed pytest command
        if status := result.returncode:
            break
    elapsed = time.monotonic() - start
    print(f"Python tests: {mode} took {elapsed:.1f}s", flush=True)
    if status == 0 and usable_baseline(database):
        base_file.write_text(f"{head}\n")
        if output := os.environ.get("GITHUB_OUTPUT"):
            with Path(output).open("a", encoding="utf-8") as handle:
                handle.write("baseline_ready=true\n")
    if summary := os.environ.get("GITHUB_STEP_SUMMARY"):
        with Path(summary).open("a", encoding="utf-8") as handle:
            handle.write(f"Python tests: **{mode}** ({reason}), {elapsed:.1f}s.\n")
    return status


if __name__ == "__main__":
    raise SystemExit(main())
