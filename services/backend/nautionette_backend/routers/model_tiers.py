"""Model tier analysis and Pareto routing endpoints."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends

from .. import model_tiers
from ..security import require_user

router = APIRouter(prefix="/api/model-tiers", dependencies=[Depends(require_user)])


@router.get("")
async def get_model_tiers() -> dict[str, Any]:
    return await model_tiers.view()


@router.post("/refresh")
async def refresh_model_tiers() -> dict[str, Any]:
    return await model_tiers.refresh(force=True)
