"""Load workflow files from the shared volume.

What an agent writes is what the worker loads. A broken file is skipped and
reported, never fatal: one bad draft must not take the worker down.
"""

from __future__ import annotations

import importlib
import logging
import os
import re
import shutil
import subprocess
import sys
from importlib import metadata
from pathlib import Path
from typing import Any

from nautionette import parse_dependencies
from nautionette.source import parse_manifest
from nautionette.workflow_authority import resource_fields
from nautionette.workflow_bundle import (
    bundle_revision,
    decode_source,
    import_entry,
    materialize_helpers,
    registered_activities,
)

log = logging.getLogger("worker.loader")

DEPENDENCY_TIMEOUT_SECONDS = int(os.environ.get("WORKFLOW_DEPS_TIMEOUT", "300"))


def _missing(dependencies: list[str]) -> list[str]:
    """Which of these are not importable yet, by distribution name."""
    absent = []
    for spec in dependencies:
        name = re.split(r"[\[<>=!~ ]", spec, maxsplit=1)[0]
        try:
            metadata.distribution(name)
        except metadata.PackageNotFoundError:
            absent.append(spec)
    return absent


def _install(dependencies: list[str]) -> tuple[bool, str | None]:
    """Resolve declared packages into the worker's own environment.

    Returns whether anything was newly installed, because a package that appears
    mid-process does not import reliably: the caller re-execs instead.
    """
    if not dependencies:
        return False, None
    absent = _missing(dependencies)
    if not absent:
        return False, None
    uv = shutil.which("uv")
    if not uv:
        return False, "uv is not available to install workflow dependencies"
    log.info("installing workflow dependencies: %s", ", ".join(sorted(absent)))
    try:
        completed = subprocess.run(  # noqa: S603 - resolved binary, fixed argv, no shell
            [uv, "pip", "install", "--python", sys.executable, *sorted(absent)],
            capture_output=True,
            text=True,
            timeout=DEPENDENCY_TIMEOUT_SECONDS,
        )
    except subprocess.TimeoutExpired:
        return False, f"dependencies did not install in {DEPENDENCY_TIMEOUT_SECONDS}s"
    if completed.returncode != 0:
        return False, (completed.stderr or completed.stdout or "uv pip install failed").strip()[:400]
    importlib.invalidate_caches()
    return True, None


def install_dependencies(directory: str) -> tuple[bool, dict[str, str]]:
    """Install everything the workflow files declare, before any of them is imported."""
    path = Path(directory)
    path.mkdir(parents=True, exist_ok=True)
    wanted: set[str] = set()
    bad_headers: dict[str, str] = {}
    for file in _workflow_files(path):
        try:
            code, _ = decode_source(file.read_bytes())
            wanted.update(parse_dependencies(code))
        except (ValueError, OSError) as exc:
            bad_headers[file.name] = str(exc)
    installed, error = _install(sorted(wanted))
    if error:
        log.error("workflow dependencies unavailable: %s", error)
    return installed, bad_headers


def _workflow_files(path: Path) -> list[Path]:
    return [file for file in sorted(path.glob("*.py")) if not file.name.startswith("_")]


def load_workflows(
    directory: str,
    bad_headers: dict[str, str] | None = None,
    *,
    runtime: Path | None = None,
    activities: list[Any] | None = None,
    references: dict[str, dict[str, str]] | None = None,
) -> tuple[list[type], list[dict[str, Any]]]:
    path = Path(directory)
    path.mkdir(parents=True, exist_ok=True)
    classes: list[type] = []
    report: list[dict[str, Any]] = []
    bad_headers = bad_headers or {}

    for file in _workflow_files(path):
        if file.name in bad_headers:
            report.append({"file": file.name, "workflows": [], "error": bad_headers[file.name]})
            log.error("skipping %s: %s", file.name, bad_headers[file.name])
            continue
        found, error = _load_file(file, runtime, activities, references)
        report.append(
            {
                "file": file.name,
                "workflows": [cls.__name__ for cls in found],
                "error": error,
            }
        )
        if error:
            log.error("skipping %s: %s", file.name, error)
        else:
            log.info("loaded %s -> %s", file.name, [cls.__name__ for cls in found] or "no workflow")
        classes.extend(found)

    seen: set[str] = set()
    unique: list[type] = []
    for cls in classes:
        definition = getattr(cls, "__temporal_workflow_definition", None)
        name = getattr(definition, "name", None) or cls.__name__
        if name in seen:
            log.warning("duplicate workflow name %s, keeping the first", name)
            continue
        seen.add(name)
        unique.append(cls)
    return unique, report


def _load_file(
    file: Path,
    runtime: Path | None,
    activities: list[Any] | None,
    references: dict[str, dict[str, str]] | None,
) -> tuple[list[type], str | None]:
    try:
        code, files = decode_source(file.read_bytes())
        fields = resource_fields(parse_manifest(code).get("inputs")) if references is not None else {}
        module_name = f"nautionette_workflow_{file.stem}"
        entry = file
        if files:
            if runtime is None or activities is None:
                raise ValueError("A worker runtime is required to load a workflow bundle")
            revision = bundle_revision(code, files)
            module_name += f"_{revision}"
            directory = runtime / module_name
            directory.mkdir(parents=True, exist_ok=True)
            materialize_helpers(directory, files)
            entry = directory / "workflow.py"
            entry.write_text(code, encoding="utf-8")
        module = import_entry(module_name, entry, code, files=files)
        found: list[type] = [
            value
            for value in vars(module).values()
            if isinstance(value, type) and getattr(value, "__temporal_workflow_definition", None)
        ]
        if files:
            assert activities is not None
            definition = getattr(found[0], "__temporal_workflow_definition", None) if found else None
            if len(found) != 1 or getattr(definition, "name", None) != file.stem:
                raise ValueError(
                    "A workflow bundle must define exactly one workflow matching its deployment name"
                )
            activities.extend(registered_activities(module, file.stem))
        if references is not None:
            for cls in found:
                definition = getattr(cls, "__temporal_workflow_definition", None)
                name = getattr(definition, "name", None) or cls.__name__
                references.setdefault(name, fields)
        return found, None
    except Exception as exc:  # noqa: BLE001 - a bad file is data, not a crash
        return [], f"{type(exc).__name__}: {exc}"
