"""Schedule discovery and calls use workflows MCP, with normal HTTP authorization."""

import json
from unittest.mock import AsyncMock

from fastapi.testclient import TestClient
from nautionette_workflow_mcp.main import app as workflow_app

from .test_api_keys import create, external
from .test_scoped_authoring import actor, bridge, call

LIST = "list_workflow_schedules"
CREATE = "create_workflow_schedule"
UPDATE = "update_workflow_schedule"
DELETE = "delete_workflow_schedule"
NAMES = (LIST, CREATE, UPDATE, DELETE)
WORKFLOW = "demo"
LEGACY_ID = "schedule-demo"
BASE = f"/api/workflows/{WORKFLOW}"
BODY = {"frequency": "weekly", "at": "07:15", "days": ["tuesday", "thursday"], "timezone": "Europe/Berlin"}


def schedule_call(tool, grant=None, **args):
    response = call(TestClient(workflow_app), tool, grant, {"name": WORKFLOW, **args})
    return response.raise_for_status().json()["result"]


def decoded(result):
    assert not result.get("isError"), result
    return json.loads(result["content"][0]["text"])


def test_manage_legacy_and_independent_schedules_over_mcp(client, backend, db, monkeypatch):
    bridge(monkeypatch)
    backend.authoring.add_workflow(WORKFLOW, manifest={"timeout_minutes": 12})
    legacy = {**BODY, "input": {"source": "legacy"}}
    created_over_http = client.post(f"{BASE}/schedule", json=legacy)
    assert created_over_http.status_code == 200
    assert created_over_http.json()["schedule_id"] == LEGACY_ID

    with actor(db, [f"workflows_{tool}" for tool in NAMES]) as grant:
        listed = decoded(schedule_call(LIST, grant))["schedules"]
        assert [(item["id"], item["input"]) for item in listed] == [(LEGACY_ID, legacy["input"])]

        # A legacy edit updates the ID in place instead of adding a duplicate.
        edited = decoded(schedule_call(UPDATE, grant, schedule_id=LEGACY_ID, body=legacy))
        assert edited["id"] == LEGACY_ID
        assert len(backend.temporal.schedule_specs) == 1

        invalid = schedule_call(CREATE, grant, body={**BODY, "timezone": "local"})
        assert invalid["isError"]
        assert len(backend.temporal.schedule_specs) == 1

        new = decoded(schedule_call(CREATE, grant, body=BODY))
        assert new["id"].startswith("sch_demo--")
        assert new["description"] == "Tue, Thu at 07:15"
        assert backend.temporal.schedule_owners == {LEGACY_ID: "test-admin", new["id"]: "test-admin"}

        other_id = new["id"].replace("sch_demo--", "sch_other--")
        assert (schedule_call(DELETE, grant, schedule_id=other_id))["isError"]

        assert decoded(schedule_call(DELETE, grant, schedule_id=new["id"])) == {"ok": True}
        assert (schedule_call(UPDATE, grant, schedule_id=new["id"], body=BODY))["isError"]
        assert list(backend.temporal.schedule_specs) == [WORKFLOW]

    assert (schedule_call(CREATE, grant, body=BODY))["isError"]
    detail = client.get(BASE).json()
    assert detail["schedule"]["input"] == legacy["input"]
    assert [item["id"] for item in detail["schedules"]] == [LEGACY_ID]
    assert not backend.temporal.started


def test_schedule_tools_require_internal_transport_live_actor_and_exact_selection(client, db, monkeypatch):
    bridge(monkeypatch)
    assert client.post("/internal/mcp/workflow-call", json={}).status_code == 401
    assert schedule_call(CREATE, body=BODY)["isError"]
    assert schedule_call(CREATE, "forged", body=BODY)["isError"]

    with actor(db, [f"backend_{CREATE}"]) as grant:
        assert schedule_call(CREATE, grant, body=BODY)["isError"]

    db.execute("INSERT INTO access_grants VALUES('workflow','demo','test-admin',0)")
    with actor(db, [f"workflows_{tool}" for tool in NAMES]) as grant:
        db.execute("UPDATE auth_users SET role='member' WHERE id='test-admin'")
        assert schedule_call(LIST, grant)["isError"]
        assert schedule_call(CREATE, grant, body=BODY)["isError"]


def test_schedule_list_reports_outage_instead_of_an_empty_list(backend, db, live, monkeypatch):
    bridge(monkeypatch)
    backend.authoring.add_workflow(WORKFLOW)
    monkeypatch.setattr(live.temporal, "workflow_schedule_ids", AsyncMock(side_effect=RuntimeError))
    with actor(db, [f"workflows_{LIST}"]) as grant:
        result = schedule_call(LIST, grant)
        assert result["isError"]
        assert "Schedules are unavailable" in result["content"][0]["text"]


def test_scoped_http_clients_keep_legacy_and_modern_schedule_routes(client, backend):
    backend.authoring.add_workflow(WORKFLOW)
    reader = external(create(client, ("workflows:read",))["secret"])
    scheduler = external(create(client, ("workflows:schedule",))["secret"])
    assert reader.get(f"{BASE}/schedules").json() == {"schedules": []}
    assert reader.post(f"{BASE}/schedules", json=BODY).status_code == 403
    assert scheduler.get(f"{BASE}/schedules").status_code == 403
    assert scheduler.post(f"{BASE}/schedule", json=BODY).status_code == 200
    modern = scheduler.post(f"{BASE}/schedules", json=BODY)
    assert modern.status_code == 200
    assert scheduler.delete(f"{BASE}/schedules/{modern.json()['id']}").status_code == 200
    assert [item["id"] for item in reader.get(f"{BASE}/schedules").json()["schedules"]] == [LEGACY_ID]
    assert scheduler.delete(f"{BASE}/schedule").status_code == 200
