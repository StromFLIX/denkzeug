"""Verify the boundaries of a new, unconfigured Denkzeug install."""

import sqlite3
from contextlib import closing

import pytest
from nautionette.artcraft import architecture
from nautionette_backend import artcraft, model_tiers, runtime
from nautionette_backend.config import settings
from nautionette_backend.db import Database


def test_database_remembers_whether_it_predates_opt_in_defaults(tmp_path):
    old = tmp_path / "old.db"
    with closing(sqlite3.connect(old)) as conn:
        conn.execute("CREATE TABLE settings (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
        conn.execute("INSERT INTO settings VALUES ('default_model', '\"custom/model\"')")
        conn.commit()
    upgraded = Database(str(old))
    assert upgraded.get_setting("legacy_install_defaults") is True
    assert upgraded.get_setting("default_model") == "custom/model"
    for _ in range(2):
        fresh = Database(str(tmp_path / "fresh.db"))
        assert fresh.get_setting("legacy_install_defaults") is False


def test_fresh_chat_has_no_model_and_only_reviewed_tools(client, db, monkeypatch):
    monkeypatch.setattr(settings, "agent_model", "")
    db.set_setting("legacy_install_defaults", False)
    chat = client.post("/api/chats", json={}).json()
    assert chat["model"] is None
    assert chat["tools"] == sorted(runtime.FIRST_PARTY_CHAT_TOOLS)
    assert {
        "workflows_write_workflow",
        "workflows_list_workflow_schedules",
        "workflows_create_workflow_schedule",
        "workflows_update_workflow_schedule",
    } <= set(chat["tools"])
    assert "workflows_delete_workflow_schedule" not in chat["tools"]
    assert not any(name.startswith("backend_") and "schedule" in name for name in chat["tools"])
    response = client.post(f"/api/chats/{chat['id']}/messages", json={"text": "Hello"})
    assert response.status_code == 409
    assert "Choose a model" in response.json()["detail"]
    assert artcraft.for_run() == []

    settings_response = client.put("/api/settings", json={"default_model": None, "default_tools": None})
    assert settings_response.status_code == 200
    assert settings_response.json()["settings"]["default_model"] is None
    assert client.post("/api/chats", json={}).json()["tools"] is None


@pytest.mark.asyncio
async def test_no_feed_is_contacted_until_enabled_and_manual_groups_work_offline(db, monkeypatch):
    async def fetch(*args, **kwargs):
        pytest.fail("An unconfigured install must not call a ranking provider")

    models = [{"id": "test/one", "integration": "test"}, {"id": "test/two", "integration": "test"}]

    async def discovered():
        return models

    monkeypatch.setattr(model_tiers, "load_catalog_models", discovered)
    monkeypatch.setattr(model_tiers.model_catalog, "payload", fetch)
    assert not (await model_tiers.refresh(enabled_only=True, catalog_models=models))["ready"]
    selection = "tier:test:smart"
    groups = model_tiers.validate_manual_groups({selection: ["test/two", "test/one"]}, models)
    db.set_setting(model_tiers.MANUAL_GROUPS_KEY, groups)
    await model_tiers.disconnect_feed()
    resolved = await model_tiers.resolve_selection(selection)
    assert resolved["primary_model"] == "test/two"
    assert [fallback["id"] for fallback in resolved["fallbacks"]] == ["test/one"]
    assert (await model_tiers.tier_options(models))[0]["id"] == selection


@pytest.mark.asyncio
async def test_enabling_one_app_queues_only_its_pinned_artifact(db, monkeypatch):
    db.set_setting("legacy_install_defaults", False)
    spec = {"app": "cadcraft", "arch": architecture(), "version": "1.0.0", "sha256": "a" * 64}
    db.set_setting(
        artcraft._CATALOG_KEY,
        {"offers": {"cadcraft": {"name": "CADCraft", "description": "", "release": spec}}},
    )
    pending = await artcraft.configure("cadcraft", {"enabled": True})
    assert pending and pending["app"] == "cadcraft"
    assert artcraft.for_run() == []

    async def install(installation_id, release):
        assert installation_id == pending["installation_id"]
        assert release == pending["release"]
        return release

    monkeypatch.setattr(artcraft.broker, "install_artcraft", install)
    await artcraft.process_queue()
    assert artcraft.for_run() == [pending]
