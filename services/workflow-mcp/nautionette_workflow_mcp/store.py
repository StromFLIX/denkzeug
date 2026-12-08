"""Files on the shared volume. Live workflows next to their drafts."""

from __future__ import annotations

import json
import os
import re
import tempfile
import time
from pathlib import Path
from typing import Any, NotRequired, TypedDict

from nautionette.manifest import normalise_manifest, validate_manifest
from nautionette.source import SourceError, find_workflow_classes, parse_manifest, unified_diff
from nautionette.workflow_bundle import bundle_revision, decode_source, encode_source, validate_files

NAME_RE = re.compile(r"^[a-z][a-z0-9_]{2,63}$")

WORKFLOWS_DIR = Path(os.environ.get("WORKFLOWS_DIR", "/workflows"))
DRAFTS_DIR = WORKFLOWS_DIR / ".drafts"


class StoreError(ValueError):
    pass


class WorkflowEntry(TypedDict):
    name: str
    path: str
    bytes: int
    updated_at: float
    manifest: dict[str, Any] | None
    title: str
    description: str
    problems: list[str]
    classes: list[str]


class WorkflowDetail(WorkflowEntry):
    code: str
    files: NotRequired[dict[str, str]]
    revision: NotRequired[str]


class DraftSummary(WorkflowEntry):
    meta: dict[str, Any]


class DraftDetail(DraftSummary):
    code: str
    diff: str
    is_new: bool
    validation: NotRequired[dict[str, Any]]


class WorkflowPublishResult(TypedDict):
    name: str
    published: bool
    diff: str
    path: str
    validation: NotRequired[dict[str, Any]]


class DraftDiscardResult(TypedDict):
    name: str
    discarded: bool


class WorkflowDeleteResult(TypedDict):
    name: str
    deleted: bool
    worker_restart: NotRequired[dict[str, Any]]


def ensure_dirs() -> None:
    WORKFLOWS_DIR.mkdir(parents=True, exist_ok=True)
    DRAFTS_DIR.mkdir(parents=True, exist_ok=True)


def check_name(name: str) -> str:
    name = (name or "").strip()
    if not NAME_RE.match(name):
        raise StoreError("name must be lowercase letters, digits and underscores, 3-64 characters")
    return name


def workflow_path(name: str) -> Path:
    return WORKFLOWS_DIR / f"{check_name(name)}.py"


def draft_path(name: str) -> Path:
    return DRAFTS_DIR / f"{check_name(name)}.py"


def draft_meta_path(name: str) -> Path:
    return DRAFTS_DIR / f"{check_name(name)}.json"


def describe(path: Path, name: str) -> WorkflowEntry:
    source, _ = decode_source(path.read_bytes())
    try:
        manifest = normalise_manifest(parse_manifest(source))
        return {
            "name": name,
            "path": str(path),
            "bytes": len(source.encode("utf-8")),
            "updated_at": path.stat().st_mtime,
            "manifest": manifest,
            "title": manifest.get("title") or name,
            "description": manifest.get("description", ""),
            "problems": validate_manifest(manifest),
            "classes": find_workflow_classes(source),
        }
    except SourceError as exc:
        return {
            "name": name,
            "path": str(path),
            "bytes": len(source.encode("utf-8")),
            "updated_at": path.stat().st_mtime,
            "manifest": None,
            "title": name,
            "description": "",
            "problems": [str(exc)],
            "classes": [],
        }


def list_workflows() -> list[WorkflowEntry]:
    ensure_dirs()
    out: list[WorkflowEntry] = []
    for path in sorted(WORKFLOWS_DIR.glob("*.py")):
        if path.name.startswith("_"):
            continue
        out.append(describe(path, path.stem))
    return out


def read_workflow(name: str) -> WorkflowDetail:
    path = workflow_path(name)
    if not path.is_file():
        raise StoreError(f"workflow '{name}' does not exist")
    entry = describe(path, name)
    code, files = decode_source(path.read_bytes())
    return {**entry, "code": code, "files": files, "revision": bundle_revision(code, files)}


def list_drafts() -> list[DraftSummary]:
    ensure_dirs()
    out: list[DraftSummary] = []
    for path in sorted(DRAFTS_DIR.glob("*.py")):
        entry = describe(path, path.stem)
        meta = draft_meta_path(path.stem)
        out.append({**entry, "meta": json.loads(meta.read_text()) if meta.is_file() else {}})
    return out


def read_draft(name: str) -> DraftDetail:
    path = draft_path(name)
    if not path.is_file():
        raise StoreError(f"draft '{name}' does not exist")
    entry = describe(path, name)
    code = path.read_text(encoding="utf-8")
    meta = draft_meta_path(name)
    live = workflow_path(name)
    return {
        **entry,
        "code": code,
        "meta": json.loads(meta.read_text()) if meta.is_file() else {},
        "diff": unified_diff(
            decode_source(live.read_bytes())[0] if live.is_file() else "",
            code,
            f"{name}.py",
        ),
        "is_new": not live.is_file(),
    }


def write_draft(name: str, code: str, message: str = "") -> DraftDetail:
    ensure_dirs()
    name = check_name(name)
    path = draft_path(name)
    path.write_text(code, encoding="utf-8")
    draft_meta_path(name).write_text(
        json.dumps({"message": message, "written_at": time.time()}, indent=2), encoding="utf-8"
    )
    return read_draft(name)


def deploy_workflow(name: str, code: str, files: dict[str, str] | None = None) -> WorkflowPublishResult:
    ensure_dirs()
    name = check_name(name)
    target = workflow_path(name)
    previous, old_files = decode_source(target.read_bytes()) if target.is_file() else ("", {})
    files = validate_files(code, old_files if files is None else files)
    source = encode_source(code, files)
    with tempfile.NamedTemporaryFile(dir=WORKFLOWS_DIR, suffix=".tmp", delete=False) as output:
        temporary = Path(output.name)
        try:
            output.write(source)
            output.flush()
            temporary.chmod(0o644)
            temporary.replace(target)
        finally:
            temporary.unlink(missing_ok=True)
    diff = unified_diff(previous, code, f"{name}.py")
    diff += "".join(
        unified_diff(old_files.get(path, ""), files.get(path, ""), f"{name}/{path}")
        for path in sorted(old_files.keys() | files.keys())
    )
    return {"name": name, "published": True, "diff": diff, "path": str(target)}


def publish_draft(name: str) -> WorkflowPublishResult:
    draft = draft_path(name)
    if not draft.is_file():
        raise StoreError(f"draft '{name}' does not exist")
    code = draft.read_text(encoding="utf-8")
    result = deploy_workflow(name, code)
    draft.unlink(missing_ok=True)
    draft_meta_path(name).unlink(missing_ok=True)
    return result


def discard_draft(name: str) -> DraftDiscardResult:
    draft_path(name).unlink(missing_ok=True)
    draft_meta_path(name).unlink(missing_ok=True)
    return {"name": name, "discarded": True}


def delete_workflow(name: str) -> WorkflowDeleteResult:
    path = workflow_path(name)
    if not path.is_file():
        raise StoreError(f"workflow '{name}' does not exist")
    path.unlink()
    return {"name": name, "deleted": True}
