"""Intelligence floors supersede statistical clustering and exclusive groups."""

import pytest
from fastapi import HTTPException
from nautionette_backend import model_levels, model_tiers
from nautionette_backend.db import db


def model(name, score, price):
    return {
        "id": f"openai/{name}",
        "canonical_slug": f"openai/{name}",
        "name": name,
        "tier": "cheap",
        "provider": "openai",
        "intelligence_index": score,
        "composite_usd_per_million": price,
        "input_usd_per_million": price,
        "output_usd_per_million": price,
        "cache_read_usd_per_million": None,
        "cache_write_usd_per_million": None,
        "is_free": price == 0,
    }


def test_floor_membership_is_inclusive_and_overlaps(client):
    rows = [model("below", 39.9, 0.1), model("boundary", 40, 0.2), model("higher", 60, 0.3)]
    catalog = [{"id": f"copilot/{m['name']}", "integration": "copilot"} for m in rows]
    groups = model_tiers.map_providers(catalog, rows)["copilot"]["tiers"]
    assert groups["smart"]["count"] == 2
    assert groups["genius"]["count"] == 1
    assert groups["cheap"]["count"] == 3
    assert groups["smart"]["primary"]["id"] == "copilot/boundary"
    assert groups["smart"]["fallbacks"][0]["id"] == "copilot/higher"
    assert groups["cheap"]["label"] == "Basic"


def test_prices_do_not_change_intelligence_membership(client):
    cheap = model("same", 45, 0)
    expensive = {**cheap, "composite_usd_per_million": 999}
    assert model_levels.classify([cheap])[0][0]["tier"] == "smart"
    assert model_levels.classify([expensive])[0][0]["tier"] == "smart"


def test_empty_provider_level_is_not_in_picker(client, monkeypatch):
    rows = [model("low", 10, 1)]
    monkeypatch.setattr(model_tiers, "stored_snapshot", lambda: {"models": rows})
    catalog = [{"id": "copilot/low", "integration": "copilot"}]
    provider = model_tiers.map_providers(catalog, rows)["copilot"]
    assert provider["available_tiers"] == ["cheap"]
    assert provider["tiers"]["genius"]["disabled_reason"] == "unmapped"


@pytest.mark.asyncio
async def test_custom_names_and_floors_preserve_agent_ids_and_reject_missing_levels(client, monkeypatch):
    rows = [model("a", 10, 0.1), model("b", 50, 0.2)]
    monkeypatch.setattr(model_tiers, "stored_snapshot", lambda: {"models": rows})
    levels = [
        {**item, "name": name, "min_score": minimum}
        for item, name, minimum in zip(
            model_levels.DEFAULTS, ["Simple", "Everyday", "Deep", "Expert"], [0, 15, 50, 90], strict=True
        )
    ]
    db.save_settings({model_levels.SETTING: model_levels.validate(levels)})
    catalog = [{"id": f"copilot/{m['name']}", "integration": "copilot"} for m in rows]
    options = await model_tiers.tier_options(catalog)
    assert [o["tier_label"] for o in options] == ["Simple", "Everyday", "Deep"]
    resolved = await model_tiers.resolve_selection("tier:copilot:smart", catalog_models=catalog)
    assert resolved["tier_label"] == "Deep"
    assert resolved["primary_model"] == "copilot/b"
    with pytest.raises(HTTPException):
        await model_tiers.resolve_selection("tier:copilot:genius", catalog_models=catalog)


def test_settings_validate_atomically_and_reload_saved_names(client):
    valid = [{**item, "name": item["name"] + " level"} for item in model_levels.DEFAULTS]
    response = client.put("/api/model-tiers/settings", json={"levels": valid})
    assert response.status_code == 200
    assert response.json()["levels"] == valid
    bad = [{**item, "min_score": 10} for item in valid]
    assert client.put("/api/model-tiers/settings", json={"levels": bad}).status_code == 422
    assert model_levels.current() == valid
