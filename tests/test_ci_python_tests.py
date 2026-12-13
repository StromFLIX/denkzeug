"""Regression tests for the CI impact selector and its conservative fallbacks."""

from __future__ import annotations

import os
import sqlite3
import subprocess
import sys
from contextlib import closing
from pathlib import Path

import pytest
import yaml

from scripts import ci_python_tests as impact

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize(
    "path",
    [
        "tests/conftest.py",
        "tests/backend/fakes.py",
        "uv.lock",
        ".python-version",
        "services/backend/nautionette_backend/db.py",
        "services/backend/nautionette_backend/migrations.py",
        "services/backend/nautionette_backend/data/api-policies.json",
        "services/agentgateway/src/index.ts",
        "scripts/ci_python_tests.py",
    ],
)
def test_shared_or_untraced_inputs_require_full_discovery(path: str):
    assert impact.requires_full([path])
    assert impact.requires_full(None)


def test_only_traced_python_and_documentation_use_selection():
    assert not impact.requires_full(
        ["services/backend/nautionette_backend/cli_tools.py", "tests/backend/test_cli.py", "docs/cli.md"]
    )


def test_full_and_selected_commands_share_discovery_and_specialized_exclusions(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests/test_new.py").touch()
    (full,) = impact.pytest_commands([], full=True)
    selected, forced = impact.pytest_commands(
        ["tests/test_new.py", "tests/test_deleted.py", *impact.SPECIALIZED], full=False
    )
    assert "--testmon-noselect" in full
    assert "--testmon-noselect" not in selected
    assert "tests" in full and "tests" in selected
    assert "--no-testmon" in forced
    assert "tests/test_new.py" in forced
    assert "tests/test_deleted.py" not in forced
    assert set(impact.ALWAYS) <= set(forced)
    for test in impact.SPECIALIZED:
        assert f"--ignore={test}" in full and f"--ignore={test}" in selected
        assert test not in forced


def test_missing_or_corrupt_database_cannot_be_used(tmp_path):
    database = tmp_path / "data.db"
    assert not impact.usable_baseline(database)
    database.write_text("not sqlite")
    assert not impact.usable_baseline(database)
    database.unlink()
    with closing(sqlite3.connect(database)) as connection, connection:
        connection.execute("CREATE TABLE test (name TEXT)")
        assert not impact.usable_baseline(database)
        connection.execute("INSERT INTO test VALUES ('test_example')")
    assert impact.usable_baseline(database)


@pytest.mark.parametrize("returncode", [0, 1])
def test_full_fallback_only_records_a_passing_baseline(tmp_path, monkeypatch, returncode):
    database = tmp_path / "data.db"
    database.write_text("corrupt")
    sha = database.with_suffix(".sha")
    sha.write_text("old\n")
    monkeypatch.setenv("TESTMON_DATAFILE", str(database))
    monkeypatch.setenv("GITHUB_SHA", "new")

    def run(args, *, check):
        assert "--testmon-noselect" in args
        assert not database.exists() and not sha.exists()
        with closing(sqlite3.connect(database)) as connection, connection:
            connection.execute("CREATE TABLE test (name TEXT)")
            connection.execute("INSERT INTO test VALUES ('test_example')")
        return subprocess.CompletedProcess(args, returncode)

    monkeypatch.setattr(impact.subprocess, "run", run)
    assert impact.main() == returncode
    if returncode == 0:
        assert sha.read_text() == "new\n"
    else:
        assert not sha.exists()


def test_workflow_uses_manual_full_and_only_saves_from_main():
    workflow = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())
    triggers = workflow[True]  # PyYAML's YAML 1.1 loader reads `on` as a boolean.
    assert "schedule" not in triggers
    assert triggers["workflow_dispatch"]["inputs"]["full"]["default"] is True
    steps = workflow["jobs"]["python"]["steps"]
    save = next(step for step in steps if step.get("uses", "").startswith("actions/cache/save@"))
    assert "github.ref == 'refs/heads/main'" in save["if"]
    assert all((ROOT / test).is_file() for test in (*impact.SPECIALIZED, *impact.ALWAYS))


def test_testmon_selects_changed_code_and_discovers_new_tests_with_xdist(tmp_path):
    source = tmp_path / "app.py"
    source.write_text("def left():\n    return 1\n\ndef right():\n    return 2\n")
    for name in ("left", "right"):
        (tmp_path / f"test_{name}.py").write_text(
            f"from app import {name}\n\ndef test_{name}():\n    assert {name}() > 0\n"
        )
    env = {**os.environ, "TESTMON_DATAFILE": str(tmp_path / "data.db"), "PYTEST_ADDOPTS": ""}
    command = [sys.executable, "-m", "pytest", "-n", "2", "--testmon", "-v"]

    def run(*args: str) -> str:
        result = subprocess.run(  # noqa: S603 - fixed pytest command against test-owned paths
            [*command, *args], cwd=tmp_path, env=env, capture_output=True, text=True, timeout=30, check=False
        )
        assert result.returncode == 0, result.stdout + result.stderr
        return result.stdout

    assert "2 passed" in run("--testmon-noselect", ".")
    source.write_text(source.read_text().replace("return 1", "return 10"))
    (tmp_path / "test_added.py").write_text("def test_added():\n    assert True\n")
    selected = run(".")
    assert "test_left.py::test_left" in selected
    assert "test_added.py::test_added" in selected
    assert "test_right.py::test_right" not in selected
    assert "2 passed" in selected
