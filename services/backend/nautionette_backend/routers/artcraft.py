"""Authenticated creative-app version management (not a generic container runner)."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Body, Depends, HTTPException, Query
from nautionette.artcraft import app_id, architecture

from .. import artcraft
from ..background import spawn
from ..schemas import (
    ArtcraftApplyUpdatesResponse,
    ArtcraftAppResponse,
    ArtcraftAppsListResponse,
    ArtcraftCleanupResponse,
    ArtcraftReleasesResponse,
)
from ..security import require_user

router = APIRouter(dependencies=[Depends(require_user)])


def _app(value: str) -> str:
    try:
        app = app_id(value)
        if artcraft.known(app):
            return app
        raise ValueError("Unknown ArtCraft app")
    except ValueError as exc:
        raise HTTPException(404, str(exc)) from exc


@router.get("/api/artcraft/apps")
async def list_creative_apps() -> ArtcraftAppsListResponse:
    """List native creative apps, selected versions and update status.

    Changes apply to new agent turns. Existing turns retain their pinned binaries.
    """
    await artcraft.refresh_catalog()
    state = artcraft.updates()
    return ArtcraftAppsListResponse(
        apps=[ArtcraftAppResponse.model_validate(item) for item in artcraft.apps()],
        architecture=architecture(),
        catalog_error=artcraft.catalog_error(),
        updates={key: value for key, value in state.items() if key != "latest"},
    )


@router.post("/api/artcraft/updates/check")
async def check_creative_app_updates() -> ArtcraftAppsListResponse:
    """Refresh all release statuses in the background without enabling updates."""
    if artcraft.begin_check():
        spawn(artcraft.check_updates(), name="artcraft-release-check")
    return await list_creative_apps()


@router.put("/api/artcraft/updates")
async def configure_creative_app_updates(
    payload: dict[str, Any] = Body(...),
) -> ArtcraftAppsListResponse:
    """Opt into hourly verified stable updates for enabled apps.

    This replaces manual version pins. Disabling does not cancel already queued updates.
    """
    artcraft.configure_updates(payload)
    if payload["automatic"] and artcraft.begin_check():
        spawn(artcraft.check_updates(), name="artcraft-auto-update-check")
    return await list_creative_apps()


@router.post("/api/artcraft/updates/apply")
async def update_all_creative_apps() -> ArtcraftApplyUpdatesResponse:
    """Queue every known newer verified stable release, with at most two installers.

    Disabled apps stay disabled. Failed or unknown discovery states are skipped.
    """
    queued = artcraft.enqueue_updates()
    spawn(artcraft.process_queue(), name="artcraft-update-queue")
    listing = await list_creative_apps()
    return ArtcraftApplyUpdatesResponse(
        apps=listing.apps,
        architecture=listing.architecture,
        catalog_error=listing.catalog_error,
        updates=listing.updates,
        queued=queued,
    )


@router.post("/api/artcraft/cleanup")
async def cleanup_creative_apps() -> ArtcraftCleanupResponse:
    """Remove unused ArtCraft versions while keeping active, pending and in-use volumes."""
    result = await artcraft.cleanup_unused()
    listing = await list_creative_apps()
    return ArtcraftCleanupResponse(
        apps=listing.apps,
        architecture=listing.architecture,
        catalog_error=listing.catalog_error,
        updates=listing.updates,
        removed=result["removed"],
        kept=result["kept"],
        in_use=result["in_use"],
        failed=result["failed"],
        total_after=result["total_after"],
    )


@router.get("/api/artcraft/apps/{app}/releases")
async def list_creative_app_releases(app: str, refresh: bool = False) -> ArtcraftReleasesResponse:
    """Discover verified stable releases from the app's fixed upstream repository."""
    return ArtcraftReleasesResponse(
        versions=[item["version"] for item in await artcraft.releases(_app(app), refresh)]
    )


@router.delete("/api/artcraft/apps/{app}")
async def uninstall_creative_app(app: str, expected_revision: int = Query(ge=0)) -> ArtcraftAppResponse:
    """Deselect an installed or queued app without touching creative files or running turns."""
    app = _app(app)
    removed_ids = artcraft.uninstall(app, expected_revision)
    if removed_ids:
        spawn(artcraft.cleanup_after_uninstall(removed_ids), name="artcraft-uninstall-cleanup")
    return ArtcraftAppResponse.model_validate(next(item for item in artcraft.apps() if item["id"] == app))


@router.put("/api/artcraft/apps/{app}")
async def configure_creative_app(app: str, payload: dict[str, Any] = Body(...)) -> ArtcraftAppResponse:
    """Install, enable, disable, or reinstall an opt-in creative app.

    Installation is asynchronous: poll list_creative_apps until ready. Failed
    verification preserves the previous version. Do not claim a started update succeeded.
    """
    await artcraft.refresh_catalog()
    app = _app(app)
    pending = await artcraft.configure(app, payload)
    if pending:
        spawn(artcraft.process_queue(), name="artcraft-update-queue")
    return ArtcraftAppResponse.model_validate(next(item for item in artcraft.apps() if item["id"] == app))
