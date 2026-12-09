"""Model tier analysis and Pareto routing endpoints."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Body, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, SecretStr

from .. import model_levels, model_tiers
from ..db import db
from ..events import bus
from ..runtime import forget_catalog
from ..schemas import ModelTiersViewResponse
from ..security import require_admin, require_user

router = APIRouter(prefix="/api/model-tiers", dependencies=[Depends(require_user)])


@router.get("", response_model=ModelTiersViewResponse, response_model_exclude_unset=True)
async def get_model_tiers() -> ModelTiersViewResponse:
    return ModelTiersViewResponse.model_validate(
        {**await model_tiers.view(), "manual_groups": model_tiers.manual_groups()}
    )


@router.put("/manual-groups", dependencies=[Depends(require_admin)])
async def replace_manual_groups(payload: dict[str, list[str]] = Body(...)) -> dict[str, list[str]]:
    models = await model_tiers.load_catalog_models()
    groups = model_tiers.validate_manual_groups(payload, models)
    db.set_setting(model_tiers.MANUAL_GROUPS_KEY, groups)
    forget_catalog()
    bus.publish("model_tiers.changed", {})
    return groups


class BenchmarkConnection(BaseModel):
    model_config = ConfigDict(extra="forbid")
    api_key: SecretStr


@router.put("/benchmark", dependencies=[Depends(require_admin)], response_model_exclude_unset=True)
async def connect_benchmarks(payload: BenchmarkConnection) -> ModelTiersViewResponse:
    key = payload.api_key.get_secret_value().strip()
    if not 1 <= len(key) <= 512 or any(not 33 <= ord(char) <= 126 for char in key):
        raise HTTPException(422, "Paste a valid Artificial Analysis API key.")
    return ModelTiersViewResponse.model_validate(await model_tiers.configure_benchmarks(key))


@router.delete("/benchmark", dependencies=[Depends(require_admin)], status_code=204)
async def disconnect_benchmarks() -> None:
    await model_tiers.disconnect_benchmarks()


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


@router.post(
    "/refresh",
    dependencies=[Depends(require_admin)],
    response_model=ModelTiersViewResponse,
    response_model_exclude_unset=True,
)
async def refresh_model_tiers() -> ModelTiersViewResponse:
    return ModelTiersViewResponse.model_validate(await model_tiers.refresh(force=True))


@router.delete("/feed", dependencies=[Depends(require_admin)], status_code=204)
async def disconnect_model_tier_feed() -> None:
    await model_tiers.disconnect_feed()
