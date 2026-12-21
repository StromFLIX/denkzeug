"""Verified creative-app artifacts, persistent update discovery and a bounded update queue."""

from __future__ import annotations

import asyncio
import json
import logging
import sqlite3
import time
from typing import Any, TypedDict, cast

import httpx
from cryptography.exceptions import InvalidSignature
from fastapi import HTTPException
from nautionette.artcraft import (
    MAX_ARCHIVE_BYTES,
    app_id,
    architecture,
    asset_name,
    release,
    release_installation_id,
    version,
)
from nautionette.ids import new_id

from . import artcraft_catalog
from .backup_write_fence import background_writer
from .clients import broker
from .clients.http import shared
from .db import db
from .events import bus

_PREFIX = "artcraft.app."
_releases: dict[str, tuple[float, list[ArtcraftReleaseItem]]] = {}
_catalog_lock = asyncio.Lock()
_CATALOG_KEY = "artcraft.catalog"


class ArtcraftReleaseItem(TypedDict):
    version: str
    release: dict[str, str]


class ArtcraftCleanupResult(TypedDict):
    removed: int
    kept: int
    in_use: int
    failed: int
    total_after: int


class ArtcraftAppSummary(TypedDict):
    id: str
    name: str
    description: str
    repository: str
    version: str | None
    latest_version: str | None
    update_available: bool
    update_error: str
    checked_at: float | None
    enabled: bool
    revision: int
    status: str
    pending_version: str | None
    error: str


_UPDATE_KEY = "artcraft.updates"
CHECK_INTERVAL = 3600
log = logging.getLogger("nautionette.artcraft")


def updates(conn: Any = None) -> dict[str, Any]:
    if conn is None:
        value = db.get_setting(_UPDATE_KEY, {})
    else:
        row = conn.execute("SELECT value FROM settings WHERE key = ?", (_UPDATE_KEY,)).fetchone()
        value = json.loads(row[0]) if row else {}
    return {"revision": 0, "automatic": False, "checking": False, "checked_at": None, **value}


def _write_updates(conn: Any, state: dict[str, Any]) -> None:
    conn.execute(
        "INSERT INTO settings (key, value) VALUES (?,?) "
        "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        (_UPDATE_KEY, json.dumps(state)),
    )


def _version_key(value: str) -> tuple[int | bool, ...]:
    base, _, suffix = value.partition("-")
    return (*map(int, base.split(".")), not bool(suffix))


class CatalogState(TypedDict, total=False):
    offers: dict[str, artcraft_catalog.Offer]
    error: str
    attempted_at: float


def _catalog_state() -> CatalogState:
    # This settings row is written only by refresh_catalog after verification.
    return cast(CatalogState, db.get_setting(_CATALOG_KEY, {}))


def catalog() -> dict[str, artcraft_catalog.Offer]:
    return _catalog_state().get("offers", {})


def _configured_apps(conn: sqlite3.Connection) -> list[str]:
    rows = conn.execute("SELECT key FROM settings WHERE key GLOB 'artcraft.app.*' ORDER BY key")
    return [row[0].removeprefix(_PREFIX) for row in rows]


def known(app: str) -> bool:
    return app in catalog() or bool(db.get_setting(_PREFIX + app))


@background_writer
async def refresh_catalog(*, force: bool = False) -> None:
    # Cache the last verified result for display, even when the feed is offline.
    # Fresh offers are needed to start new installs, not to use pinned artifacts.
    async with _catalog_lock:
        state = _catalog_state()
        if not force and time.time() - state.get("attempted_at", 0) < 300:
            return
        try:
            state = {"offers": await artcraft_catalog.discover(), "error": ""}
        except (httpx.HTTPError, InvalidSignature, ValueError):
            log.warning("Could not refresh signed ArtCraft catalog", exc_info=True)
            state["error"] = "Could not load the ArtCraft catalog. Installed apps are unchanged."
        db.set_setting(_CATALOG_KEY, {**state, "attempted_at": time.time()})


def catalog_error() -> str:
    return _catalog_state().get("error", "")


def _read(app: str, conn: Any = None) -> dict[str, Any]:
    if conn is None:
        value = db.get_setting(_PREFIX + app, {})
    else:
        row = conn.execute("SELECT value FROM settings WHERE key = ?", (_PREFIX + app,)).fetchone()
        value = json.loads(row[0]) if row else {}
    return {
        "revision": 0,
        "enabled": False,
        "active": None,
        "pending": None,
        "installing": False,
        "error": "",
        **value,
    }


def _write(conn: Any, app: str, state: dict[str, Any]) -> None:
    conn.execute(
        "INSERT INTO settings (key, value) VALUES (?,?) "
        "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        (_PREFIX + app, json.dumps(state)),
    )


def apps() -> list[ArtcraftAppSummary]:
    result: list[ArtcraftAppSummary] = []
    discovery = _catalog_state()
    offers = discovery.get("offers", {})
    with db.transaction() as conn:
        states = {app: _read(app, conn) for app in dict.fromkeys([*offers, *_configured_apps(conn)])}
    for app, state in states.items():
        offer = offers.get(app)
        active = state["active"]
        current_version = active["release"]["version"] if active else None
        latest_version = offer["release"]["version"] if offer else None
        result.append(
            {
                "id": app,
                "name": offer["name"] if offer else app,
                "description": offer["description"] if offer else "",
                "repository": f"https://github.com/storytold/{app}",
                "version": current_version,
                "latest_version": latest_version,
                "update_available": bool(
                    current_version
                    and latest_version
                    and not discovery.get("error")
                    and _version_key(latest_version) > _version_key(current_version)
                ),
                "update_error": "",
                "checked_at": discovery.get("attempted_at"),
                "enabled": bool(active and state["enabled"]),
                "revision": state["revision"],
                "status": ("installing" if state["installing"] else "queued")
                if state["pending"]
                else "ready",
                "pending_version": state["pending"]["release"]["version"] if state["pending"] else None,
                "error": state["error"],
            }
        )
    return result


def for_run() -> list[dict[str, Any]]:
    # Read a coherent snapshot before handing the call to the broker. Updating
    # settings never replaces files already mounted by an active turn.
    with db.transaction() as conn:
        result = []
        for app in _configured_apps(conn):
            state = _read(app, conn)
            if state["enabled"] and state["active"]:
                result.append(state["active"])
        return result


def _asset(app: str, data: dict[str, Any]) -> dict[str, str]:
    selected = version(str(data.get("tag_name", "")).removeprefix("v"))
    arch = architecture()
    assets = {item.get("name"): item for item in data.get("assets", [])}
    for cli in (True, False):
        name = asset_name(app, selected, arch, cli=cli)
        asset = assets.get(name, {})
        digest = str(asset.get("digest", ""))
        if digest.startswith("sha256:") and 0 < asset.get("size", 0) <= MAX_ARCHIVE_BYTES:
            return release({"app": app, "version": selected, "arch": arch, "sha256": digest[7:]})
    raise ValueError("Release has no SHA-256-verified native CLI for this server architecture")


async def releases(app: str, refresh: bool = False) -> list[ArtcraftReleaseItem]:
    app_id(app)
    cached = _releases.get(app)
    if not refresh and cached and time.monotonic() - cached[0] < 300:
        return cached[1]
    try:
        response = await shared().get(
            f"https://api.github.com/repos/storytold/{app}/releases",
            params={"per_page": 20},
            headers={"Accept": "application/vnd.github+json", "User-Agent": "Nautionette-ArtCraft"},
            timeout=15,
        )
        response.raise_for_status()
        items: list[ArtcraftReleaseItem] = []
        for data in response.json():
            if data.get("draft") or data.get("prerelease"):
                continue
            try:
                spec = _asset(app, data)
            except ValueError:
                continue
            if "-" not in spec["version"]:
                items.append({"version": spec["version"], "release": spec})
        items.sort(key=lambda item: _version_key(str(item["version"])), reverse=True)
    except (httpx.HTTPError, ValueError, TypeError, AttributeError) as exc:
        raise HTTPException(
            502, "ArtCraft release lookup is unavailable or rate-limited; retry later"
        ) from exc
    _releases[app] = (time.monotonic(), items)
    return items


async def resolve(app: str, selected: str) -> dict[str, str]:
    offer = catalog().get(app)
    if offer and offer["release"]["version"] == selected:
        if catalog_error():
            raise HTTPException(
                503, "The ArtCraft catalog could not be refreshed; retry before installing this release"
            )
        return offer["release"]
    # Look up older exact pins without a release-list scan.
    try:
        response = await shared().get(
            f"https://api.github.com/repos/storytold/{app}/releases/tags/v{selected}",
            headers={"Accept": "application/vnd.github+json", "User-Agent": "Nautionette-ArtCraft"},
            timeout=15,
        )
        if response.status_code == 404:
            raise HTTPException(422, "That ArtCraft release does not exist")
        response.raise_for_status()
        data = response.json()
        if data.get("draft"):
            raise ValueError("Draft releases cannot be installed")
        spec = _asset(app, data)
        if spec["version"] != selected:
            raise ValueError("Release tag does not match the requested version")
        return spec
    except (httpx.HTTPError, ValueError, TypeError, AttributeError) as exc:
        raise HTTPException(
            422, "Release is unavailable or lacks a verified native CLI for this server"
        ) from exc


def uninstall(app: str, expected_revision: int) -> list[str]:
    with db.transaction() as conn:
        state = _read(app, conn)
        if state["revision"] != expected_revision:
            raise HTTPException(409, "App settings changed; reload before uninstalling")
        if state["installing"]:
            raise HTTPException(409, "Wait for verification to finish before uninstalling")
        removed_ids: list[str] = []
        for entry in (state["active"], state["pending"]):
            if entry:
                identifier = entry.get("installation_id")
                removed_ids.append(
                    identifier if isinstance(identifier, str) else release_installation_id(entry["release"])
                )
        if not removed_ids:
            return []
        # Keep the revision (including for apps still in the catalog) so a
        # stale client cannot immediately re-enable a removed installation.
        state.update(
            active=None,
            pending=None,
            installing=False,
            enabled=False,
            error="",
            revision=state["revision"] + 1,
        )
        _write(conn, app, state)
    bus.publish("artcraft.changed", {"app": app})
    return removed_ids


async def configure(app: str, payload: dict[str, Any]) -> dict[str, Any] | None:
    app_id(app)
    if not payload.keys() & {"enabled", "version", "reinstall"} or payload.keys() - {
        "enabled",
        "version",
        "reinstall",
        "expected_revision",
    }:
        raise HTTPException(422, "Provide enabled, version, or reinstall, with optional expected_revision")
    if "reinstall" in payload and (payload["reinstall"] is not True or "version" in payload):
        raise HTTPException(422, "To reinstall the active version, provide reinstall: true without a version")
    if "enabled" in payload and type(payload["enabled"]) is not bool:
        raise HTTPException(422, "enabled must be a boolean")
    if "expected_revision" in payload and type(payload["expected_revision"]) is not int:
        raise HTTPException(422, "expected_revision must be an integer")
    spec = None
    current = _read(app)
    if payload.get("reinstall"):
        if not current["active"]:
            raise HTTPException(422, "This app has no installed version to repair")
        spec = current["active"]["release"]
    elif "version" in payload:
        try:
            selected = version(payload["version"])
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        if not current["active"] or current["active"]["release"]["version"] != selected:
            spec = await resolve(app, selected)
    elif payload.get("enabled") and not current["active"]:
        offer = catalog().get(app)
        if not offer or catalog_error():
            raise HTTPException(
                503, "No verified stable release available. Retry loading the ArtCraft catalog."
            )
        spec = offer["release"]
    with db.transaction() as conn:
        state = _read(app, conn)
        if state["revision"] != payload.get("expected_revision", current["revision"]):
            raise HTTPException(409, "App settings changed; reload before saving")
        if state["pending"]:
            raise HTTPException(409, "This app update is still being verified; wait before changing it")
        if spec:
            state["pending"] = {"app": app, "release": spec, "installation_id": new_id("art")}
            state["installing"] = False
        state.update(
            enabled=payload.get("enabled", state["enabled"]), error="", revision=state["revision"] + 1
        )
        _write(conn, app, state)
    bus.publish("artcraft.changed", {"app": app})
    return state["pending"]


def retained_installation_ids() -> list[str]:
    """Return every active and pending installation ID to preserve."""
    keep: set[str] = set()
    with db.transaction() as conn:
        for app in _configured_apps(conn):
            state = _read(app, conn)
            for key in ("active", "pending"):
                entry = state.get(key)
                if isinstance(entry, dict):
                    keep.add(entry.get("installation_id") or release_installation_id(entry["release"]))
    return sorted(keep)


async def cleanup_unused(only_ids: list[str] | None = None) -> ArtcraftCleanupResult:
    """Remove unused ArtCraft volumes while keeping active, pending and in-use turns."""
    try:
        keep = retained_installation_ids()
        raw = (
            await broker.cleanup_artcraft(keep)
            if only_ids is None
            else await broker.cleanup_artcraft(keep, only_ids=only_ids)
        )
    except httpx.HTTPError as exc:
        raise HTTPException(
            503, "Unused version cleanup is temporarily unavailable; try again shortly."
        ) from exc
    result: ArtcraftCleanupResult = {
        "removed": int(raw.get("removed", 0)),
        "kept": int(raw.get("kept", 0)),
        "in_use": int(raw.get("in_use", 0)),
        "failed": int(raw.get("failed", 0)),
        "total_after": int(raw.get("total_after", 0)),
    }
    if result["removed"]:
        bus.publish("artcraft.changed", {})
    return result


@background_writer
async def cleanup_after_uninstall(removed_ids: list[str]) -> None:
    try:
        await cleanup_unused(removed_ids)
    except HTTPException:
        log.warning("ArtCraft uninstall cleanup unavailable; unused versions remain eligible for cleanup")


_INSTALL_FAILURES = {
    "ArtCraft release failed checksum/extraction/headless MCP verification": (
        "The signed release could not be unpacked or did not pass the headless MCP check."
    ),
    "Pinned ArtCraft release asset is unavailable": "The pinned archive is no longer available from GitHub.",
    "Pinned ArtCraft release archive is unavailable": "GitHub did not serve the pinned archive.",
    "Pinned ArtCraft release archive was not found": "GitHub did not find the pinned archive.",
    "Release checksum mismatch": "The downloaded archive did not match the pinned checksum.",
    "Release archive exceeds 384 MiB": "The archive exceeds Denkzeug’s 384 MiB download limit.",
    "Could not stage the verified ArtCraft archive": (
        "The installer could not copy the archive into its tool volume."
    ),
}


def _broker_detail(exc: httpx.HTTPStatusError) -> str:
    try:
        return str(exc.response.json().get("detail", ""))
    except (ValueError, AttributeError):
        return ""


async def finish_install(pending: dict[str, Any]) -> bool:
    error, retry = "", False
    cleaned = False
    while True:
        try:
            result = await broker.install_artcraft(pending["installation_id"], pending["release"])
            if result != pending["release"]:
                raise ValueError("Installer returned a different release")
            break
        except Exception as exc:
            detail = ""
            retry = isinstance(exc, httpx.TransportError)
            if isinstance(exc, httpx.HTTPStatusError):
                retry = exc.response.status_code == 503
                if exc.response.status_code == 422:
                    # Fixed broker messages only; never expose arbitrary upstream logs.
                    detail = _broker_detail(exc)
                    if "ArtCraft artifact storage limit reached" in detail and not cleaned:
                        cleaned = True
                        try:
                            reclaimed = await cleanup_unused()
                            if reclaimed["removed"] > 0:
                                continue
                        except HTTPException:
                            pass
                    retry = any(
                        message in detail
                        for message in (
                            "already being prepared",
                            "Two ArtCraft installations",
                            "Agent image is not ready",
                        )
                    )
            if not retry:
                log.warning(
                    "ArtCraft install failed for %s %s: %s",
                    pending["app"],
                    pending["release"].get("version", ""),
                    detail or type(exc).__name__,
                )
            if retry:
                error = (
                    "Waiting for the app installer. The working version is unchanged; "
                    "this queued update will retry."
                )
            elif "ArtCraft artifact storage limit reached" in detail:
                error = (
                    "Storage limit reached (128 installed versions). "
                    "Use Remove unused versions to free space, then retry."
                )
            else:
                error = _INSTALL_FAILURES.get(detail, "The installer could not verify this release.")
            break
    with db.transaction() as conn:
        state = _read(pending["app"], conn)
        if state["pending"] != pending:
            return True
        if not error:
            state["active"] = pending
        elif not retry and state["active"]:
            error += " The previous version is unchanged."
        state.update(
            pending=pending if retry else None, installing=False, error=error, revision=state["revision"] + 1
        )
        _write(conn, pending["app"], state)
    bus.publish("artcraft.changed", {"app": pending["app"]})
    return not retry


def recover_installations() -> None:
    with db.transaction() as conn:
        discovery = updates(conn)
        discovery["checking"] = False
        _write_updates(conn, discovery)
        for app in _configured_apps(conn):
            state = _read(app, conn)
            if state["pending"]:
                # The fixed broker installer can verify/reuse a completed volume
                # after a lost response. Keep the exact release and artifact ID.
                state.update(installing=False, revision=state["revision"] + 1)
                _write(conn, app, state)


def begin_check() -> bool:
    with db.transaction() as conn:
        state = updates(conn)
        if state["checking"]:
            return False
        state["checking"] = True
        _write_updates(conn, state)
    return True


@background_writer
async def check_updates() -> None:
    """Called after begin_check. Refresh the single signed feed."""
    try:
        await refresh_catalog(force=True)
    finally:
        with db.transaction() as conn:
            state = updates(conn)
            state.update(checking=False, checked_at=time.time())
            _write_updates(conn, state)
        bus.publish("artcraft.changed", {})
    # Re-read the preference: disabling auto-update while discovery is running
    # must not enqueue new updates. Already queued work intentionally continues.
    enqueue_updates(automatic_only=True)
    await process_queue()
    if catalog_error():
        return
    try:
        await cleanup_unused()
    except HTTPException:
        log.warning("Automatic ArtCraft unused-version cleanup failed; will retry on next check")


def configure_updates(payload: dict[str, Any]) -> None:
    if (
        set(payload) != {"automatic", "expected_revision"}
        or type(payload["automatic"]) is not bool
        or type(payload["expected_revision"]) is not int
    ):
        raise HTTPException(422, "Provide automatic (boolean) and expected_revision (integer)")
    with db.transaction() as conn:
        state = updates(conn)
        if state["revision"] != payload["expected_revision"]:
            raise HTTPException(409, "Update preferences changed; reload before saving")
        state.update(automatic=payload["automatic"], revision=state["revision"] + 1)
        _write_updates(conn, state)
    bus.publish("artcraft.changed", {})


def enqueue_updates(*, automatic_only: bool = False) -> list[str]:
    queued = []
    offers = catalog()
    if catalog_error():
        return queued
    with db.transaction() as conn:
        if automatic_only and not updates(conn)["automatic"]:
            return queued
        for app in _configured_apps(conn):
            offer = offers.get(app)
            state = _read(app, conn)
            if (
                not offer
                or not state["active"]
                or state["pending"]
                or (automatic_only and not state["enabled"])
            ):
                continue
            spec = offer["release"]
            current = state["active"]["release"]["version"]
            if _version_key(spec["version"]) <= _version_key(current):
                continue
            state.update(
                pending={"app": app, "release": spec, "installation_id": new_id("art")},
                installing=False,
                error="",
                revision=state["revision"] + 1,
            )
            _write(conn, app, state)
            queued.append(app)
    bus.publish("artcraft.changed", {})
    return queued


@background_writer
async def process_queue() -> None:
    """Database claims bound all request/maintenance dispatchers to two installers."""
    while True:
        selected = []
        with db.transaction() as conn:
            states = [(app, _read(app, conn)) for app in _configured_apps(conn)]
            capacity = 2 - sum(bool(state["installing"]) for _, state in states)
            for app, state in states:
                if len(selected) >= capacity:
                    break
                if state["pending"] and not state["installing"]:
                    state["installing"] = True
                    _write(conn, app, state)
                    selected.append(state["pending"])
        if not selected:
            return
        bus.publish("artcraft.changed", {})
        completed = await asyncio.gather(*(finish_install(pending) for pending in selected))
        if not all(completed):
            return  # maintenance retries delayed jobs, without a busy request loop


@background_writer
async def _maintain_once() -> None:
    try:
        state = updates()
        if (
            not state["checking"]
            and bool(for_run())
            and (not state["checked_at"] or time.time() - state["checked_at"] >= CHECK_INTERVAL)
            and begin_check()
        ):
            await check_updates()
        await process_queue()
    except Exception:
        log.exception("Creative-app maintenance failed; will retry")


async def maintenance() -> None:
    """Discovery works even with Settings closed; opt-in updates run hourly."""
    while True:
        await _maintain_once()
        await asyncio.sleep(30)
