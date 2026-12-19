"""Immutable package/config revisions. Secret values never enter profile or turn JSON."""

from __future__ import annotations

import json
import re
import sqlite3
import time
from typing import Any

import httpx
from fastapi import HTTPException
from nautionette.ids import new_id
from nautionette.pi_packages import configuration, filters, installation_source, revision_id

from .backup_write_fence import background_writer
from .clients import broker
from .db import db
from .events import bus
from .pi_package_secrets import seal, unseal

# Removed packages stay runnable for historical and pinned selections. Repair
# installs into a fresh volume, switching the mapping only after validation.
_RUNNABLE = {"ready", "repairing", "archived"}


def installation(installation_id: str) -> dict[str, Any]:
    try:
        revision_id(installation_id)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    row = db.one("SELECT * FROM pi_package_installations WHERE id = ?", (installation_id,))
    if not row:
        raise HTTPException(404, "Package installation not found")
    return {**row, "metadata": json.loads(row["metadata"]), "allow_scripts": bool(row["allow_scripts"])}


def library_installation(installation_id: str) -> dict[str, Any]:
    """Expose a selectable default without adopting any agent's private configuration.

    Legacy artifacts get a fresh, empty default. Existing revision IDs never move.
    The conditional update also makes concurrent library reads safe.
    """
    item = installation(installation_id)
    if item["status"] == "ready" and not item["default_revision_id"]:
        default = create_revision({"installation_id": installation_id})
        db.execute(
            "UPDATE pi_package_installations SET default_revision_id = ? "
            "WHERE id = ? AND default_revision_id IS NULL",
            (default["id"], installation_id),
        )
        item = installation(installation_id)
    return item


def configure_library(installation_id: str, payload: dict[str, Any]) -> dict[str, Any]:
    if payload.keys() - {"previous_id", "filters", "configuration"}:
        raise HTTPException(422, "Unknown library configuration field")
    item = library_installation(installation_id)
    if (
        item["status"] != "ready"
        or not item["default_revision_id"]
        or payload.get("previous_id") != item["default_revision_id"]
    ):
        raise HTTPException(409, "Library configuration changed; reload before saving")
    updated = create_revision({**payload, "installation_id": installation_id})
    changed = db.execute(
        "UPDATE pi_package_installations SET default_revision_id = ? "
        "WHERE id = ? AND status = 'ready' AND default_revision_id = ?",
        (updated["id"], installation_id, payload["previous_id"]),
    )
    if not changed.rowcount:
        raise HTTPException(409, "Library configuration changed; reload before saving")
    bus.publish("agent.package.changed", {"installation_id": installation_id})
    return updated


def _ensure_installer_slot(conn: sqlite3.Connection) -> None:
    running = conn.execute(
        "SELECT COUNT(*) FROM pi_package_installations WHERE status IN ('installing', 'repairing')"
    ).fetchone()[0]
    if running >= 2:
        raise HTTPException(409, "Two package installations are already running; retry shortly")


def enqueue_install(source: str, allow_scripts: bool) -> str:
    installation_id = new_id("pkg")
    with db.transaction() as conn:
        _ensure_installer_slot(conn)
        conn.execute(
            "INSERT INTO pi_package_installations (id, source, allow_scripts, status, created_at) "
            "VALUES (?,?,?,?,?)",
            (installation_id, source, int(allow_scripts), "installing", time.time()),
        )
    return installation_id


def _artifact_id(item: dict[str, Any]) -> str:
    return revision_id(item["metadata"].get("artifact_id", item["id"]))


async def artifact_status(installation_id: str) -> str:
    item = installation(installation_id)
    if item["status"] != "ready":
        raise HTTPException(409, "Only installed packages can be checked")
    try:
        return await broker.package_artifact_status(_artifact_id(item))
    except (httpx.HTTPError, ValueError) as exc:
        raise HTTPException(503, "Could not check the package artifact; retry shortly") from exc


def archive(installation_id: str) -> None:
    item = installation(installation_id)
    changed = db.execute(
        "UPDATE pi_package_installations SET status = CASE WHEN status = 'ready' "
        "THEN 'archived' ELSE 'archived_failed' END WHERE id = ? AND status IN ('ready', 'failed')",
        (item["id"],),
    )
    if not changed.rowcount:
        raise HTTPException(409, "Package is already removed or an installation is in progress")
    bus.publish("agent.package.changed", {"installation_id": installation_id})


def _pinned_source(item: dict[str, Any]) -> str:
    resolved = item["metadata"].get("resolved")
    source = installation_source(resolved)
    ref = source["spec"].removeprefix(source["name"] + "@") if source["kind"] == "npm" else source["ref"]
    pattern = r"\d+\.\d+\.\d+(?:[-+][0-9A-Za-z.+-]+)?" if source["kind"] == "npm" else r"[a-f0-9]{40}"
    if not re.fullmatch(pattern, ref):
        raise ValueError("Package source is not pinned")
    return str(resolved)


async def begin_repair(installation_id: str) -> None:
    item = installation(installation_id)
    # Never fall back to a moving tag or branch when restoring a pinned selection.
    try:
        _pinned_source(item)
    except ValueError as exc:
        raise HTTPException(409, "No valid pinned source; install a new copy instead") from exc
    if await artifact_status(installation_id) != "missing":
        raise HTTPException(409, "Only missing artifacts can be reinstalled")
    with db.transaction() as conn:
        _ensure_installer_slot(conn)
        changed = conn.execute(
            "UPDATE pi_package_installations SET status = 'repairing', error = '' "
            "WHERE id = ? AND status = 'ready' AND json(metadata) = json(?)",
            (installation_id, json.dumps(item["metadata"])),
        )
        if not changed.rowcount:
            raise HTTPException(409, "Installation changed; reload before reinstalling")


@background_writer
async def finish_repair(installation_id: str) -> None:
    item = installation(installation_id)
    artifact_id = new_id("pkg")
    metadata = item["metadata"]
    expected = {key: metadata.get(key) for key in ("root", "resolved", "integrity")}
    try:
        replacement = await broker.install_package(
            artifact_id, _pinned_source(item), item["allow_scripts"], expected=expected
        )
        replacement["artifact_id"] = artifact_id
        db.execute(
            "UPDATE pi_package_installations SET status = 'ready', metadata = ? "
            "WHERE id = ? AND status = 'repairing'",
            (json.dumps(replacement), installation_id),
        )
    except Exception:
        db.execute(
            "UPDATE pi_package_installations SET status = 'ready', error = ? "
            "WHERE id = ? AND status = 'repairing'",
            (
                "Reinstallation failed. Restore a backup or install a new copy and select it instead.",
                installation_id,
            ),
        )
    finally:
        bus.publish("agent.package.changed", {"installation_id": installation_id})


@background_writer
async def finish_install(installation_id: str) -> None:
    row = installation(installation_id)
    try:
        metadata = await broker.install_package(installation_id, row["source"], row["allow_scripts"])
        db.execute(
            "UPDATE pi_package_installations SET status = 'ready', metadata = ? "
            "WHERE id = ? AND status = 'installing'",
            (json.dumps(metadata), installation_id),
        )
    except Exception:
        # Never reflect arbitrary HTTP bodies, registry output or lifecycle logs.
        db.execute(
            "UPDATE pi_package_installations SET status = 'failed', error = ? WHERE id = ?",
            (
                "Installation failed. Check image readiness, public source/version and package dependencies; "
                "retry with a new installation.",
                installation_id,
            ),
        )
    finally:
        bus.publish("agent.package.changed", {"installation_id": installation_id})


def recover_installations() -> None:
    db.execute(
        "UPDATE pi_package_installations SET status = 'failed', error = ? WHERE status = 'installing'",
        ("Installation interrupted by backend restart; retry with a new installation.",),
    )
    db.execute(
        "UPDATE pi_package_installations SET status = 'ready', error = ? WHERE status = 'repairing'",
        ("Reinstallation interrupted by backend restart; check the artifact and retry.",),
    )


def _revision(revision: str) -> dict[str, Any]:
    try:
        revision_id(revision)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    row = db.one("SELECT * FROM pi_package_revisions WHERE id = ?", (revision,))
    if not row:
        raise HTTPException(422, "Package configuration revision not found")
    return {**row, "filters": json.loads(row["filters"]), "configuration": unseal(row["configuration"])}


def public_revision(revision: str) -> dict[str, Any]:
    row = _revision(revision)
    return {
        **row,
        "configuration": {kind: dict.fromkeys(entries) for kind, entries in row["configuration"].items()},
    }


def create_revision(payload: dict[str, Any]) -> dict[str, Any]:
    if payload.keys() - {"installation_id", "filters", "configuration", "previous_id"}:
        raise HTTPException(422, "Unknown package configuration field")
    item = installation(payload.get("installation_id", ""))
    if item["status"] not in _RUNNABLE:
        raise HTTPException(409, "Only successfully installed artifacts can be selected")
    previous = _revision(payload["previous_id"]) if payload.get("previous_id") else None
    if previous and previous["installation_id"] != item["id"]:
        raise HTTPException(422, "Previous revision must belong to the same installation")
    try:
        selected = filters(payload.get("filters", {}))
        config = configuration(
            payload.get("configuration", {}), previous["configuration"] if previous else None
        )
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    revision = new_id("pkgr")
    db.execute(
        "INSERT INTO pi_package_revisions (id, installation_id, filters, configuration, created_at) "
        "VALUES (?,?,?,?,?)",
        (revision, item["id"], json.dumps(selected), seal(config), time.time()),
    )
    return public_revision(revision)


def selection(value: Any) -> list[str]:
    if not isinstance(value, list) or len(value) > 20:
        raise HTTPException(422, "packages must contain at most 20 configuration revision IDs")
    seen = set()
    targets = {"env": set(), "files": set()}
    for item in value:
        try:
            revision_id(item)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        row = _revision(item)
        installed = installation(row["installation_id"])
        if installed["status"] not in _RUNNABLE or row["installation_id"] in seen:
            raise HTTPException(422, "Select each ready package installation only once")
        seen.add(row["installation_id"])
        for kind, entries in row["configuration"].items():
            if targets[kind].intersection(entries):
                raise HTTPException(422, "Selected packages have conflicting configuration keys/paths")
            targets[kind].update(entries)
    return list(value)


def for_run(revisions: list[str]) -> list[dict[str, Any]]:
    selection(revisions)
    result = []
    for revision in revisions:
        row = _revision(revision)
        installed = installation(row["installation_id"])
        result.append(
            {
                "installation_id": _artifact_id(installed),
                "root": installed["metadata"]["root"],
                "filters": row["filters"],
                "configuration": row["configuration"],
            }
        )
    return result
