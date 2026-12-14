"""The worker's private gate uses immutable start metadata and current permissions."""

import pytest
from nautionette.workflow_authority import guarded_queue
from nautionette_backend.config import settings
from nautionette_backend.schedules import schedule_workflow_name

from ..conftest import INTERNAL_TOKEN

HEADERS = {"X-Internal-Token": INTERNAL_TOKEN}
PATH = "/internal/runs/authorize-inputs"


@pytest.fixture
def execution(client, backend):
    db = backend.db
    db.execute(
        "INSERT INTO agent_profiles(id,name,description,created_at,updated_at) VALUES('agent-a','A','',0,0)"
    )
    chat = client.post("/api/chats", json={"title": "Private schedule target"}).json()["id"]
    references = {"agent": "agent", "chat": "chat"}
    backend.authoring.add_workflow(
        "typed_job",
        manifest={
            "inputs": {
                "type": "object",
                "properties": {
                    key: {"type": "string", "x_resource": {"kind": kind}} for key, kind in references.items()
                },
                "required": list(references),
            }
        },
    )
    start = backend.temporal.executions["workflow-id"] = {
        "workflow_type": "typed_job",
        "task_queue": guarded_queue(settings.temporal_task_queue),
        "schedule_id": "schedule-typed_job",
        "owner_user_id": "test-admin",
    }
    backend.temporal.histories["workflow-id"] = [{"input": {"agent": "agent-a", "chat": chat}}]
    request = {
        "workflow_id": "workflow-id",
        "run_id": "run-id",
        "workflow": "typed_job",
        "references": references,
    }
    assert schedule_workflow_name(start["schedule_id"]) == request["workflow"]
    return start, request


def test_gate_requires_internal_auth_and_uses_server_values(client, execution):
    _, request = execution
    assert client.post(PATH, json=request).status_code == 401
    assert client.post(PATH, headers=HEADERS, json=request).status_code == 200
    assert client.post(PATH, headers=HEADERS, json={**request, "references": {}}).status_code == 409


@pytest.mark.parametrize(
    "change,status",
    [
        ("missing_owner", 403),
        ("deleted_owner", 403),
        ("disabled_owner", 403),
        ("wrong_schedule", 403),
        ("workflow_revoked", 403),
        ("agent_revoked", 400),
        ("agent_deleted", 400),
        ("chat_deleted", 400),
        ("chat_transferred", 400),
    ],
)
def test_gate_denies_after_save(client, backend, execution, change, status):
    start, request = execution
    assert client.post(PATH, headers=HEADERS, json=request).status_code == 200
    if change == "missing_owner":
        start.pop("owner_user_id")
    elif change == "wrong_schedule":
        start["schedule_id"] = "schedule-other"
    elif change == "deleted_owner":
        backend.db.execute("DELETE FROM auth_users WHERE id='test-admin'")
    elif change == "disabled_owner":
        backend.db.execute("UPDATE auth_users SET status='suspended' WHERE id='test-admin'")
    elif change in {"workflow_revoked", "agent_revoked"}:
        backend.db.execute("UPDATE auth_users SET role='member' WHERE id='test-admin'")
        if change == "agent_revoked":
            backend.db.execute("INSERT INTO access_grants VALUES('workflow','typed_job','test-admin',0)")
            backend.db.execute("INSERT INTO access_grants VALUES('agent','agent-a','test-admin',0)")
            assert client.post(PATH, headers=HEADERS, json=request).status_code == 200
            backend.db.execute("DELETE FROM access_grants WHERE kind='agent' AND resource_id='agent-a'")
    elif change == "agent_deleted":
        backend.db.execute("DELETE FROM agent_profiles WHERE id='agent-a'")
    elif change == "chat_deleted":
        backend.db.execute("DELETE FROM chats")
    elif change == "chat_transferred":
        backend.db.execute("UPDATE chats SET owner_user_id='someone-else'")
    response = client.post(PATH, headers=HEADERS, json=request)
    assert response.status_code == status, response.text
    assert not backend.temporal.started


def test_continued_execution_cannot_replace_the_original_owner(client, backend, execution):
    start, request = execution
    backend.temporal.executions[("workflow-id", "original")] = {**start, "owner_user_id": "deleted"}
    start.update(first_run_id="original", schedule_id=None)
    assert client.post(PATH, headers=HEADERS, json=request).status_code == 403
    backend.temporal.executions[("workflow-id", "original")]["owner_user_id"] = "test-admin"
    assert client.post(PATH, headers=HEADERS, json=request).status_code == 200


def test_resource_run_requires_human_and_records_real_actor(client, backend, execution):
    saved = backend.temporal.histories["workflow-id"][0]["input"]
    manual = client.post("/api/workflows/typed_job/run", json={"input": saved})
    assert manual.status_code == 200
    assert backend.temporal.executions[manual.json()["workflow_id"]]["owner_user_id"] == "test-admin"
    assert (
        client.post("/internal/workflows/typed_job/run", headers=HEADERS, json={"input": saved}).status_code
        == 403
    )
