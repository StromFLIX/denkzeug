"""Model tier analysis and Pareto routing endpoints."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Body, Depends

from .. import model_levels, model_tiers
from ..db import db
from ..events import bus
from ..runtime import forget_catalog
from ..security import require_user

router = APIRouter(prefix="/api/model-tiers", dependencies=[Depends(require_user)])


@router.get("")
async def get_model_tiers() -> dict[str, Any]:
    return await model_tiers.view()


@router.put("/settings")
async def update_model_levels(payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
    levels = model_levels.validate(payload.get("levels"))
    db.save_settings({model_levels.SETTING: levels})
    forget_catalog()
    bus.publish("model_tiers.changed", {})
    return await model_tiers.view()


@router.post("/refresh")
async def refresh_model_tiers() -> dict[str, Any]:
    return await model_tiers.refresh(force=True)
