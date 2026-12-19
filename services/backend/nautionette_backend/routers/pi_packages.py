"""Authenticated package catalog and installation/configuration management."""

from __future__ import annotations

import re
import time
from typing import Any, TypedDict
from urllib.parse import quote

import httpx
from fastapi import APIRouter, Body, Depends, HTTPException, Query, Response
from nautionette.pi_packages import installation_source

from .. import pi_packages
from ..background import spawn
from ..clients.http import shared
from ..db import db
from ..security import require_user

router = APIRouter(dependencies=[Depends(require_user)])
_NPM_REGISTRY = "https://registry.npmjs.org"


class CatalogPackage(TypedDict):
    name: str
    version: str
    description: str


class PackageSearchResult(TypedDict):
    packages: list[CatalogPackage]
    next_offset: int | None


_search_cache: dict[tuple[str, int], tuple[float, PackageSearchResult]] = {}


def _catalog_package(value: object) -> CatalogPackage | None:
    if not isinstance(value, dict):
        return None
    name, version, keywords = value.get("name"), value.get("version"), value.get("keywords")
    if not isinstance(keywords, list) or "pi-package" not in keywords:
        return None
    if not isinstance(name, str) or not isinstance(version, str):
        return None
    try:
        installation_source(f"npm:{name}@{version}")
    except ValueError:
        return None
    return {"name": name, "version": version, "description": str(value.get("description", ""))[:500]}


async def _exact_package(query: str) -> CatalogPackage | None:
    try:
        source = installation_source(f"npm:{query.removeprefix('npm:')}")
    except ValueError:
        return None
    name = source["name"]
    selector = source["spec"].removeprefix(name).removeprefix("@") or "latest"
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._+-]*", selector):
        return None  # The manifest endpoint accepts versions and tags, not ranges.

    # npm's search index can omit an existing package even for its exact name.
    # Fetch only one manifest, not the package's entire version history.
    try:
        response = await shared().get(
            f"{_NPM_REGISTRY}/{quote(name, safe='')}/{quote(selector, safe='')}", timeout=3
        )
        response.raise_for_status()
        package = _catalog_package(response.json())
    except (httpx.HTTPError, ValueError):
        return None  # Metadata errors or a missing package shouldn't break fuzzy search.
    return package if package and package["name"] == name else None


async def _search_catalog(query: str, offset: int) -> PackageSearchResult:
    if offset == 0 and (exact := await _exact_package(query)):
        return {"packages": [exact], "next_offset": None}
    try:
        response = await shared().get(
            f"{_NPM_REGISTRY}/-/v1/search",
            params={"text": f"keywords:pi-package {query}", "size": 20, "from": offset},
            timeout=10,
        )
        response.raise_for_status()
        data = response.json()
        items = [
            package
            for item in data.get("objects", [])
            if isinstance(item, dict) and (package := _catalog_package(item.get("package")))
        ]
        return {
            "packages": items,
            "next_offset": offset + 20 if offset + 20 < data.get("total", 0) else None,
        }
    except (httpx.HTTPError, ValueError, TypeError, AttributeError) as exc:
        raise HTTPException(502, "npm package search is unavailable; retry or install by source") from exc


@router.get("/api/pi-packages/search")
async def search_packages(
    q: str = Query(default="", max_length=120), offset: int = Query(default=0, ge=0, le=1000)
) -> PackageSearchResult:
    key = (q.strip(), offset)
    cached = _search_cache.get(key)
    if cached and time.monotonic() - cached[0] < 300:
        return cached[1]
    result = await _search_catalog(*key)
    if len(_search_cache) >= 100:
        _search_cache.clear()
    _search_cache[key] = (time.monotonic(), result)
    return result


@router.get("/api/pi-packages/installations")
async def list_installations() -> dict[str, Any]:
    return {
        "installations": [
            pi_packages.library_installation(row["id"])
            for row in db.query(
                "SELECT id FROM pi_package_installations "
                "WHERE status NOT IN ('archived', 'archived_failed') ORDER BY created_at DESC"
            )
        ]
    }


@router.post("/api/pi-packages/installations", status_code=202)
async def install_package(payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
    if payload.keys() - {"source", "allow_scripts"} or type(payload.get("allow_scripts", False)) is not bool:
        raise HTTPException(422, "Provide source and optional boolean allow_scripts")
    try:
        installation_source(payload.get("source"))
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    installation_id = pi_packages.enqueue_install(
        payload["source"].strip(), payload.get("allow_scripts", False)
    )
    spawn(pi_packages.finish_install(installation_id), name=f"package-{installation_id}")
    return pi_packages.installation(installation_id)


@router.get("/api/pi-packages/installations/{installation_id}/artifact")
async def check_artifact(installation_id: str) -> dict[str, str]:
    return {"status": await pi_packages.artifact_status(installation_id)}


@router.post("/api/pi-packages/installations/{installation_id}/reinstall", status_code=202)
async def reinstall_package(installation_id: str) -> dict[str, Any]:
    await pi_packages.begin_repair(installation_id)
    spawn(pi_packages.finish_repair(installation_id), name=f"package-repair-{installation_id}")
    return pi_packages.installation(installation_id)


@router.delete("/api/pi-packages/installations/{installation_id}", status_code=204)
async def archive_package(installation_id: str) -> Response:
    """Remove from the library without invalidating pinned revisions or queued turns."""
    pi_packages.archive(installation_id)
    return Response(status_code=204)


@router.patch("/api/pi-packages/installations/{installation_id}/configuration")
async def configure_installation(installation_id: str, payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
    return pi_packages.configure_library(installation_id, payload)


@router.get("/api/pi-packages/revisions/{revision_id}")
async def get_revision(revision_id: str) -> dict[str, Any]:
    return pi_packages.public_revision(revision_id)


@router.post("/api/pi-packages/revisions", status_code=201)
async def create_revision(payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
    return pi_packages.create_revision(payload)
