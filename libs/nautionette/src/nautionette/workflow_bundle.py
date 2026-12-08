"""Atomic storage and isolated package imports for multi-file workflows."""

from __future__ import annotations

import hashlib
import importlib.util
import json
import re
import sys
from collections.abc import Callable
from pathlib import Path
from types import ModuleType

MAX_SOURCE_BYTES = 256_000
MAX_FILES = 64
_HEADER = b"# denkzeug-workflow-bundle-v1 "
_COMPONENT = re.compile(r"[A-Za-z_][A-Za-z0-9_]*\Z")


def validate_files(code: str, files: object) -> dict[str, str]:
    if files is None:
        files = {}
    if not isinstance(files, dict) or len(files) >= MAX_FILES:
        raise ValueError(
            f"Expected a mapping of Python paths to source (at most {MAX_FILES} files including workflow.py)"
        )
    if code.startswith(_HEADER.decode()):
        raise ValueError("Reserved workflow bundle header")
    total = len(code.encode("utf-8"))
    result: dict[str, str] = {}
    for path, value in files.items():
        if not isinstance(path, str) or not path.endswith(".py") or len(path) > 240:
            raise ValueError("Invalid workflow bundle path; expected a relative Python module path")
        parts = path[:-3].split("/")
        if not all(_COMPONENT.fullmatch(part) and part != "__pycache__" for part in parts):
            raise ValueError("Invalid workflow bundle path; expected a relative Python module path")
        if parts[0] == "workflow" or not isinstance(value, str):
            raise ValueError("workflow.py is reserved; bundle sources must be text")
        if parts[0] == "__init__" or "__init__" in parts[:-1]:
            raise ValueError("The bundle entry point replaces root __init__.py")
        total += len(value.encode("utf-8"))
        result[path] = value
    if total > MAX_SOURCE_BYTES:
        raise ValueError(f"Workflow source exceeds {MAX_SOURCE_BYTES} bytes")
    # Python otherwise silently chooses one of foo.py and foo/__init__.py.
    for path in result:
        parts = path.split("/")
        if any("/".join(parts[:i]) + ".py" in result for i in range(1, len(parts))):
            raise ValueError("A bundle module and package cannot share a name")
    return result


def encode_source(code: str, files: dict[str, str]) -> bytes:
    source = code.encode("utf-8")
    if not files:
        if source.startswith(_HEADER):
            raise ValueError("Reserved workflow bundle header")
        return source
    return _HEADER + json.dumps(files, sort_keys=True, separators=(",", ":")).encode() + b"\n" + source


def decode_source(source: bytes) -> tuple[str, dict[str, str]]:
    if not source.startswith(_HEADER):
        return source.decode("utf-8"), {}
    header, _, body = source.partition(b"\n")
    code = body.decode("utf-8")
    return code, validate_files(code, json.loads(header[len(_HEADER) :]))


def bundle_revision(code: str, files: dict[str, str] | None = None) -> str:
    return hashlib.sha256(encode_source(code, files or {})).hexdigest()


def materialize_helpers(directory: Path, files: dict[str, str]) -> None:
    for relative, source in files.items():
        path = directory / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(source, encoding="utf-8")


def registered_activities(module: ModuleType, workflow_name: str) -> list[Callable[..., object]]:
    # Explicit registration avoids picking up imported built-ins and re-exports.
    activities = getattr(module, "ACTIVITIES", [])
    if not isinstance(activities, (list, tuple)):
        raise ValueError("ACTIVITIES must be a list or tuple of @activity.defn callables")
    seen: set[str] = set()
    for fn in activities:
        definition = getattr(fn, "__temporal_activity_definition", None)
        name = getattr(definition, "name", None)
        if not callable(fn) or not isinstance(name, str) or name in seen:
            raise ValueError("ACTIVITIES must contain unique named @activity.defn callables")
        if not name.startswith(workflow_name + ".") or name == workflow_name + ".":
            raise ValueError(f"Custom activity names must start with '{workflow_name}.'")
        seen.add(name)
    return list(activities)


def import_entry(name: str, path: Path, code: str, *, files: dict[str, str]) -> ModuleType:
    spec = importlib.util.spec_from_file_location(
        name, path, submodule_search_locations=[str(path.parent)] if files else None
    )
    if spec is None or spec.loader is None:
        raise ValueError("Entry point could not be loaded as a Python module")
    module = importlib.util.module_from_spec(spec)
    module.__dict__["__denkzeug_revision__"] = bundle_revision(code, files)
    sys.modules[name] = module
    try:
        exec(compile(code, str(path), "exec", dont_inherit=True), module.__dict__)  # noqa: S102
    except BaseException:
        for key in tuple(sys.modules):
            if key == name or key.startswith(name + "."):
                sys.modules.pop(key, None)
        raise
    return module
