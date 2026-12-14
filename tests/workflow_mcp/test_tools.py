import json

import httpx
import pytest
from nautionette_workflow_mcp import tools


@pytest.fixture
def registered():
    class Registry:
        def __init__(self):
            self.tools = {}

        def tool(self, **metadata):
            def register(function):
                self.tools[function.__name__] = function
                return function

            return register

    server = Registry()
    tools._register(server)
    return server.tools


async def test_run_history_is_advertised_read_only():
    from mcp.server.mcpserver import MCPServer

    server = MCPServer("workflow-test")
    tools._register(server)
    catalog = {tool.name: tool for tool in await server.list_tools()}
    for name in ("list_runs", "read_run"):
        assert catalog[name].annotations.read_only_hint is True
        assert catalog[name].input_schema["properties"]["compact"]["default"] is True
    assert "cursor" in catalog["list_runs"].input_schema["properties"]
    assert (
        catalog["run_workflow"].annotations is None or not catalog["run_workflow"].annotations.read_only_hint
    )


async def test_schedule_tools_advertise_structured_recurrence():
    from mcp.server.mcpserver import MCPServer

    server = MCPServer("workflow-test")
    tools._register(server)
    catalog = {tool.name: tool for tool in await server.list_tools()}
    assert {"schedule_workflow", "unschedule_workflow"}.isdisjoint(catalog)
    assert catalog["list_workflow_schedules"].annotations.read_only_hint is True
    assert catalog["create_workflow_schedule"].annotations.idempotent_hint is False
    for name in ("create_workflow_schedule", "update_workflow_schedule"):
        schema = catalog[name].input_schema
        body = schema["properties"]["body"]
        assert body["discriminator"]["propertyName"] == "frequency"
        assert {item["$ref"].split("/")[-1] for item in body["oneOf"]} == {
            "HourlySchedule",
            "DailySchedule",
            "WeeklySchedule",
            "MonthlySchedule",
        }
        daily = schema["$defs"]["DailySchedule"]
        assert {"frequency", "at", "timezone"} <= set(daily["required"])
        assert "cron" not in daily["properties"]
    assert set(catalog["delete_workflow_schedule"].input_schema["required"]) == {"name", "schedule_id"}


async def test_write_deploys_through_backend_without_creating_a_draft(registered, workflows, monkeypatch):
    calls = []

    async def post(path, payload):
        calls.append((path, payload))
        return {"published": True, "ready": True, "name": "demo", "diff": "+code"}

    monkeypatch.setattr(tools.backend, "post", post)
    result = json.loads(await registered["write_workflow"]("demo", "code", "repair"))
    assert result["published"] and result["ready"]
    assert calls == [("/internal/workflows/demo/deploy", {"code": "code", "message": "repair"})]
    assert list((workflows / ".drafts").glob("*.py")) == []


async def test_run_starts_immediately_and_returns_the_run_id(registered, monkeypatch):
    async def post(path, payload):
        assert path == "/internal/workflows/demo/run"
        assert payload == {"input": {"value": 3}}
        return {"workflow_id": "demo-run"}

    monkeypatch.setattr(tools.backend, "post", post)
    assert json.loads(await registered["run_workflow"]("demo", {"value": 3})) == {"workflow_id": "demo-run"}


async def test_deploy_returns_validation_errors_for_the_agent_to_repair(registered, monkeypatch):
    async def post(path, payload):
        request = httpx.Request("POST", "http://backend/deploy")
        response = httpx.Response(
            400, request=request, json={"detail": {"validation": {"errors": ["bad code"]}}}
        )
        raise httpx.HTTPStatusError("invalid", request=request, response=response)

    monkeypatch.setattr(tools.backend, "post", post)
    result = json.loads(await registered["write_workflow"]("demo", "bad code"))
    assert result["ok"] is False
    assert result["error"]["validation"]["errors"] == ["bad code"]


async def test_invalid_names_are_not_forwarded_to_backend(registered):
    assert "error" in json.loads(await registered["run_workflow"]("../bad"))
    assert json.loads(await registered["write_workflow"]("../bad", "code"))["published"] is False
    assert "error" in json.loads(await registered["delete_workflow"]("../bad"))


async def test_delete_uses_backend_cleanup_instead_of_unlinking_directly(registered, workflows, monkeypatch):
    calls = []
    path = workflows / "demo.py"
    path.write_text("keep until backend cleanup succeeds")

    async def post(route, payload):
        calls.append((route, payload))
        return {"name": "demo", "deleted": True}

    monkeypatch.setattr(tools.backend, "post", post)
    assert json.loads(await registered["delete_workflow"]("demo")) == {"name": "demo", "deleted": True}
    assert calls == [("/internal/workflows/demo/delete", {})]
    assert path.exists()


async def test_delete_backend_failure_does_not_remove_the_file(registered, workflows, monkeypatch):
    path = workflows / "demo.py"
    path.write_text("keep for retry")

    async def post(route, payload):
        raise httpx.ConnectError("backend unavailable")

    monkeypatch.setattr(tools.backend, "post", post)
    result = json.loads(await registered["delete_workflow"]("demo"))
    assert result["ok"] is False
    assert path.exists()
