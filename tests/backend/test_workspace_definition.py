from nautionette.workspace_definition import read_workspace, revision
from nautionette_backend.workspace_graph import project_workspace

CODE = """MANIFEST = {"schema": 1, "name": "demo",
    "inputs": {"type": "object", "properties": {"days": {"type": "integer"}}}, "outputs": {"type": "object"}}
WORKSPACE = {"steps": [
    {"id": "read", "title": "Read evidence", "kind": "activity"},
    {"id": "verify", "title": "Verify evidence", "kind": "transform", "after": ["read"],
     "fields": {"days": {"type": "integer", "title": "Days", "minimum": 1, "maximum": 14}}},
]}
WORKSPACE_OVERRIDES = {}
"""


def test_save_workspace_uses_optimistic_revision_and_updates_only_the_literal(client, backend):
    backend.authoring.add_workflow("demo", code=CODE)
    url = "/api/workflows/demo/workspace"
    change = {"revision": revision(CODE), "values": {"verify": {"days": {"source": "literal", "value": 8}}}}
    preview = client.post(url, json=change)
    assert preview.status_code == 200, preview.text
    assert "+WORKSPACE_OVERRIDES" in preview.json()["diff"]
    assert backend.authoring.workflows["demo"]["code"] == CODE
    assert client.post(url, json={**change, "publish": True}).status_code == 200
    source = backend.authoring.workflows["demo"]["code"]
    assert revision(source) == preview.json()["revision"]
    assert source.split("WORKSPACE_OVERRIDES")[0] == CODE.split("WORKSPACE_OVERRIDES")[0]
    assert client.post(url, json=change).status_code == 409
    invalid = {
        "revision": revision(source),
        "values": {"verify": {"days": {"source": "literal", "value": 99}}},
    }
    assert client.post(url, json=invalid).status_code == 422


def test_map_has_immutable_snapshot_and_distinguishes_iterations_and_unmapped_activity():
    declaration = read_workspace(CODE, {})
    assert declaration is not None
    definition, _ = declaration
    graph = {
        "nodes": [
            {"id": "event-4", "activity_id": "dz-workspace-v1"},
            {"id": "event-7", "activity_id": "dz:read:2:3:1"},
            {"id": "event-9", "activity_id": "dz:read:3:3:2"},
            {"id": "event-11", "activity_id": "4"},
        ],
        "edges": [{"source": "workflow", "target": "event-4"}, {"source": "event-4", "target": "event-7"}],
    }
    project_workspace(
        [{"workspace": {"revision": revision(CODE), "definition": definition.model_dump()}}], graph
    )
    assert graph["workspace"]["revision"] == revision(CODE)
    assert graph["nodes"][0]["iteration"] == [3, 1]
    assert graph["nodes"][1]["invocation"] == 3
    assert "step_id" not in graph["nodes"][-1]
    assert graph["edges"] == [{"source": "workflow", "target": "event-7"}]
