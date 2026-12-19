"""Workflows, drafts and the settings the app keeps beside them."""

from __future__ import annotations

import pytest


@pytest.fixture
def digest(backend):
    backend.authoring.add_workflow(
        "url_digest",
        manifest={
            "schema": 1,
            "name": "url_digest",
            "timeout_minutes": 12,
            "inputs": {
                "type": "object",
                "properties": {"url": {"type": "string"}},
                "required": ["url"],
            },
        },
    )
    return backend


def test_listing_merges_schedules_and_local_settings(client, digest):
    client.post(
        "/api/workflows/url_digest/schedule",
        json={
            "frequency": "daily",
            "at": "08:00",
            "timezone": "Europe/Berlin",
            "input": {"url": "https://a"},
        },
    )
    workflow = client.get("/api/workflows").json()["workflows"][0]
    assert workflow["schedule"]["description"] == "Every day at 08:00"
    assert workflow["schedule"]["timezone"] == "Europe/Berlin"
    assert workflow["settings"] == {
        "name": "url_digest",
        "chat_list_name": "",
        "disabled": False,
        "chat_mode": "same",
        "chat_id": None,
        "self_healing": {
            "enabled": False,
            "max_attempts": 1,
            "model": None,
            "reasoning_effort": None,
        },
    }


def test_a_temporal_that_is_down_does_not_take_the_list_with_it(client, digest, live, monkeypatch):
    async def refuse():
        raise RuntimeError("temporal is unreachable")

    monkeypatch.setattr(live.temporal, "schedules", refuse)
    workflow = client.get("/api/workflows").json()["workflows"][0]
    assert workflow["schedule"] is None


def test_one_workflow_carries_its_run_history(client, digest):
    client.post("/api/workflows/url_digest/run", json={"input": {"url": "https://example.com"}})
    workflow = client.get("/api/workflows/url_digest").json()
    assert len(workflow["runs"]) == 1
    assert workflow["runs"][0]["trigger"] == "manual"


def test_a_workflow_can_be_disabled(client, digest):
    updated = client.patch("/api/workflows/url_digest/settings", json={"disabled": True}).json()
    assert updated["disabled"] is True
    response = client.post("/api/workflows/url_digest/run", json={})
    assert response.status_code == 409
    assert response.json()["detail"] == "url_digest is disabled"


def test_the_chat_mode_is_one_of_two_words(client, digest):
    assert client.patch("/api/workflows/url_digest/settings", json={"chat_mode": "new"}).status_code == 200
    response = client.patch("/api/workflows/url_digest/settings", json={"chat_mode": "wherever"})
    assert response.status_code == 400


def test_workflow_chat_list_name_round_trip(client, digest):
    base = "/api/workflows/url_digest"
    assert client.patch(f"{base}/settings", json={"chat_list_name": "x" * 33}).status_code == 422
    result = client.patch(f"{base}/settings", json={"chat_list_name": "  Digest  ", "chat_mode": "new"})
    assert result.status_code == 200
    assert result.json()["chat_list_name"] == "Digest"
    assert client.get(base).json()["settings"]["chat_list_name"] == "Digest"
    cleared = client.patch(f"{base}/settings", json={"chat_list_name": " "}).json()
    assert cleared["chat_list_name"] == "" and cleared["chat_mode"] == "new"


def test_deleting_a_workflow_forgets_its_settings(client, digest):
    client.patch("/api/workflows/url_digest/settings", json={"disabled": True})
    response = client.delete("/api/workflows/url_digest").json()
    assert response == {
        "name": "url_digest",
        "deleted": True,
        "worker_restart": {"ok": True, "restarted": ["worker-1"], "grace_seconds": 60},
    }
    assert digest.broker.restarts == 1
    assert digest.db.query("SELECT * FROM workflow_settings") == []


@pytest.mark.parametrize("ok", [True, False])
def test_deletion_preserves_authoring_restart_result_without_starting_a_second_restart(
    client, digest, live, monkeypatch, ok
):
    from unittest.mock import AsyncMock

    from nautionette_backend.routers import workflows

    duplicate = AsyncMock()
    monkeypatch.setattr(workflows, "restart_worker", duplicate)
    result = {"name": "url_digest", "deleted": True, "worker_restart": {"ok": ok}}

    async def authored(name):
        assert name == "url_digest"
        return result

    monkeypatch.setattr(live.authoring, "delete_workflow", authored)
    assert client.delete("/api/workflows/url_digest").json() == result
    duplicate.assert_not_called()


def test_validation_is_handed_straight_to_the_authoring_service(client, digest):
    digest.authoring.validation = {"valid": False, "errors": ["no MANIFEST"]}
    assert client.post("/api/workflows/validate", json={"name": "x", "code": ""}).json() == {
        "valid": False,
        "errors": ["no MANIFEST"],
    }


# -------------------------------------------------------------------- schedules


def test_scheduling_needs_a_time_and_valid_timezone(client, digest):
    missing_time = client.post(
        "/api/workflows/url_digest/schedule",
        json={"frequency": "daily", "timezone": "Europe/Berlin"},
    )
    unknown_zone = client.post(
        "/api/workflows/url_digest/schedule",
        json={"frequency": "daily", "at": "08:00", "timezone": "local"},
    )

    assert missing_time.status_code == 422
    assert unknown_zone.status_code == 422
    assert "valid IANA timezone" in str(unknown_zone.json()["detail"])


def test_a_schedule_can_be_set_and_taken_away(client, digest):
    result = client.post(
        "/api/workflows/url_digest/schedule",
        json={
            "frequency": "weekly",
            "at": "08:00",
            "days": ["monday", "friday"],
            "timezone": "Europe/Berlin",
            "input": {"url": "https://a"},
        },
    ).json()
    assert result == {
        "schedule_id": "schedule-url_digest",
        "frequency": "weekly",
        "at": "08:00",
        "days": ["monday", "friday"],
        "timezone": "Europe/Berlin",
        "description": "Mon, Fri at 08:00",
        "input": {"url": "https://a"},
        "paused": False,
        "next_run": None,
        "next_runs": [],
    }
    assert digest.temporal.schedule_specs["url_digest"]["input"] == {"url": "https://a"}
    assert digest.temporal.schedule_specs["url_digest"]["timeout_minutes"] == 12

    workflow = client.get("/api/workflows/url_digest").json()
    assert workflow["schedule"]["input"] == {"url": "https://a"}

    assert client.delete("/api/workflows/url_digest/schedule").json() == {"ok": True}
    assert digest.temporal.schedule_specs == {}


def test_scheduling_rejects_invalid_workflow_input(client, digest):
    response = client.post(
        "/api/workflows/url_digest/schedule",
        json={"frequency": "daily", "at": "08:00", "timezone": "UTC"},
    )
    assert response.status_code == 400
    assert digest.temporal.schedule_specs == {}


def test_scheduling_requires_a_deployed_workflow(client, backend):
    with pytest.raises(RuntimeError, match="does not exist"):
        client.post(
            "/api/workflows/missing/schedule",
            json={"frequency": "daily", "at": "08:00", "timezone": "UTC"},
        )
    assert backend.temporal.schedule_specs == {}


def test_multiple_schedules_can_be_managed_independently(client, digest):
    base = "/api/workflows/url_digest"
    request = {"frequency": "daily", "at": "08:00", "timezone": "UTC", "input": {"url": "https://a"}}
    assert client.post(f"{base}/schedule", json=request).status_code == 200
    first = client.post(f"{base}/schedules", json=request).json()["id"]
    second = client.post(f"{base}/schedules", json=request).json()["id"]
    assert first != second

    changed = {**request, "at": "09:00", "input": {"url": "https://b"}}
    assert client.put(f"{base}/schedules/{second}", json=changed).json()["at"] == "09:00"
    detail = client.get(base).json()
    assert detail["schedule"]["id"] == "schedule-url_digest"
    entries = {item["id"]: item for item in detail["schedules"]}
    assert entries[first]["input"] == request["input"]
    assert entries[second]["input"] == changed["input"]
    summaries = client.get("/api/workflows").json()["workflows"][0]["schedules"]
    assert {item["id"] for item in summaries} == set(entries)
    assert all("input" not in item for item in summaries)

    digest.authoring.add_workflow("other_flow")
    assert client.put(f"/api/workflows/other_flow/schedules/{second}", json=request).status_code == 404
    assert client.delete(f"/api/workflows/other_flow/schedules/{second}").status_code == 404
    assert client.delete(f"{base}/schedules/{second}").status_code == 200
    assert client.put(f"{base}/schedules/{second}", json=request).status_code == 404
    assert client.delete(f"{base}/schedule").status_code == 200
    assert [item["id"] for item in client.get(base).json()["schedules"]] == [first]


def test_workflow_disable_enable_and_delete_apply_to_all_schedules(client, digest):
    base = "/api/workflows/url_digest"
    request = {"frequency": "daily", "at": "08:00", "timezone": "UTC", "input": {"url": "https://a"}}
    for _ in range(2):
        assert client.post(f"{base}/schedules", json=request).status_code == 200
    for disabled in (True, False):
        assert client.patch(f"{base}/settings", json={"disabled": disabled}).status_code == 200
        entries = client.get(base).json()["schedules"]
        assert len(entries) == 2
        assert all(item["paused"] == disabled for item in entries)
        if disabled:
            assert client.post(f"{base}/schedules", json=request).status_code == 409
    assert client.delete(base).status_code == 200
    assert digest.temporal.schedule_specs == {}


# ----------------------------------------------------------------------- drafts


def test_a_draft_can_be_read_approved_or_thrown_away(client, digest):
    digest.authoring.drafts["new_flow"] = {"name": "new_flow", "code": "MANIFEST = {}\n", "diff": "+++"}
    assert client.get("/api/drafts").json()["drafts"][0]["name"] == "new_flow"
    assert client.get("/api/drafts/new_flow").json()["code"] == "MANIFEST = {}\n"

    published = client.post("/api/drafts/new_flow/approve").json()
    assert published["published"] is True
    assert "worker_restart" in published
    assert "new_flow" in digest.authoring.workflows

    digest.authoring.drafts["other"] = {"name": "other", "code": "", "diff": ""}
    assert client.delete("/api/drafts/other").json() == {"name": "other", "discarded": True}


def test_approving_reports_a_worker_that_would_not_restart(client, digest):
    digest.broker.restart_error = RuntimeError("docker is unreachable")
    digest.authoring.drafts["new_flow"] = {"name": "new_flow", "code": "", "diff": ""}
    published = client.post("/api/drafts/new_flow/approve").json()
    assert published["worker_restart"] == {"ok": False, "error": "docker is unreachable"}
