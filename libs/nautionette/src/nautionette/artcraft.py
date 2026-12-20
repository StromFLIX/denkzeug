"""ArtCraft release and mount contracts (no arbitrary code sources)."""

from __future__ import annotations

import hashlib
import json
import platform
import re
from typing import Any

TOOL_NAMES = frozenset({"craft_apps", "craft_tools", "craft_call"})
_VERSION = re.compile(r"[0-9]{1,4}\.[0-9]{1,4}\.[0-9]{1,4}(?:-[a-zA-Z0-9][a-zA-Z0-9.-]{0,40})?")


MAX_APPS = 64
MAX_ARCHIVE_BYTES = 384 * 1024 * 1024


def app_id(value: Any) -> str:
    if not isinstance(value, str) or not re.fullmatch(r"[a-z][a-z0-9-]{0,62}", value):
        raise ValueError("Invalid ArtCraft app ID")
    return value


def version(value: Any) -> str:
    if not isinstance(value, str) or not _VERSION.fullmatch(value):
        raise ValueError("Use an exact release version, for example 0.8.0 (not latest, a URL or a branch)")
    return value


def architecture() -> str:
    arch = {"amd64": "x86_64", "arm64": "aarch64"}.get(platform.machine(), platform.machine())
    if arch not in {"x86_64", "aarch64"}:
        raise ValueError("ArtCraft requires Linux x86_64 or aarch64")
    return arch


def release(value: Any) -> dict[str, str]:
    if not isinstance(value, dict) or set(value) != {"app", "version", "arch", "sha256"}:
        raise ValueError("Invalid ArtCraft release specification")
    app_id(value["app"])
    version(value["version"])
    if value["arch"] != architecture():
        raise ValueError("ArtCraft release architecture does not match this server")
    if not isinstance(value["sha256"], str) or not re.fullmatch(r"[a-f0-9]{64}", value["sha256"]):
        raise ValueError("ArtCraft releases require a SHA-256 digest")
    return dict(value)


def installation_id(value: Any) -> str:
    if not isinstance(value, str) or not re.fullmatch(r"(?:art_)?[a-f0-9]{32}", value):
        raise ValueError("Invalid ArtCraft installation ID")
    return value


def asset_name(app: str, selected_version: str, arch: str, *, cli: bool = False) -> str:
    suffix = "-cli" if cli else ""
    return f"{app}{suffix}-{selected_version}-linux-{arch}.tar.gz"


def release_installation_id(spec: dict[str, str]) -> str:
    """Content-addressed defaults survive image upgrades and pin queued turns."""
    return hashlib.sha256(json.dumps(release(spec), sort_keys=True).encode()).hexdigest()[:32]


def runtime_selection(value: Any) -> list[dict[str, Any]]:
    if not isinstance(value, list) or len(value) > MAX_APPS:
        raise ValueError("Invalid ArtCraft runtime selection")
    seen = set()
    for item in value:
        if not isinstance(item, dict) or set(item) - {"app", "release", "installation_id"}:
            raise ValueError("Invalid ArtCraft runtime entry")
        app = app_id(item.get("app"))
        if app in seen:
            raise ValueError("Duplicate ArtCraft runtime entry")
        seen.add(app)
        spec = release(item.get("release"))
        if spec["app"] != app:
            raise ValueError("ArtCraft app/release mismatch")
        if "installation_id" in item:
            installation_id(item["installation_id"])
        # Legacy queued jobs have no installation ID. The broker derives their
        # exact content-addressed volume and fails closed if it is not prepared.
        # Never substitute the current default for a previously pinned release.
    return value
