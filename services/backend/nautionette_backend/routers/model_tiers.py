"""Model tier analysis and Pareto routing endpoints."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Body, Depends, HTTPException

from .. import model_levels, model_tiers
from ..db import db
from ..events import bus
from ..runtime import forget_catalog
from ..schemas import ModelTiersViewResponse
from ..security import require_user

router = APIRouter(prefix="/api/model-tiers", dependencies=[Depends(require_user)])


@router.get("", response_model=ModelTiersViewResponse, response_model_exclude_unset=True)
async def get_model_tiers() -> ModelTiersViewResponse:
    return ModelTiersViewResponse.model_validate(await model_tiers.view())


@router.put("/settings", response_model=ModelTiersViewResponse, response_model_exclude_unset=True)
async def update_model_levels(payload: dict[str, Any] = Body(...)) -> ModelTiersViewResponse:
    if not isinstance(payload, dict) or ("levels" not in payload and "failover" not in payload):
        raise HTTPException(422, "Provide levels and/or failover settings")
    updates: dict[str, Any] = {}
    if "levels" in payload:
        updates[model_levels.SETTING] = model_levels.validate(payload.get("levels"))
    if "failover" in payload:
        failover = model_tiers.validate_failover_settings(payload.get("failover"))
        updates[model_tiers.STICKY_FAILOVER_ENABLED_KEY] = failover["sticky_enabled"]
        updates[model_tiers.STICKY_FAILOVER_MINUTES_KEY] = failover["sticky_minutes"]
    db.save_settings(updates)
    if "levels" in payload:
        forget_catalog()
    bus.publish("model_tiers.changed", {})
    if "failover" in payload:
        bus.publish("settings.changed", {})
    return ModelTiersViewResponse.model_validate(await model_tiers.view())


@router.post("/refresh", response_model=ModelTiersViewResponse, response_model_exclude_unset=True)
async def refresh_model_tiers() -> ModelTiersViewResponse:
    return ModelTiersViewResponse.model_validate(await model_tiers.refresh(force=True))
