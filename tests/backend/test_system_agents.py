"""System profiles are configurable without becoming general-purpose chat agents."""

import pytest
from nautionette_backend import agent_profiles, chat_titles, model_tiers
from nautionette_backend.system_agent_definitions import CHAT_TITLE_AGENT_ID, SYSTEM_AGENTS


def test_system_profiles_seed_without_overwriting_an_existing_name(client, db):
    db.execute("DELETE FROM agent_profiles WHERE system = 1")
    existing = client.post("/api/agents", json={"name": "Chat Title Writer"}).json()
    agents = {agent["id"]: agent for agent in client.get("/api/agents?include_system=true").json()["agents"]}
    assert agents[existing["id"]]["name"] == "Chat Title Writer"
    assert set(agents) == {*SYSTEM_AGENTS, existing["id"]}
    assert agents[CHAT_TITLE_AGENT_ID]["name"] != existing["name"]
    assert agents[CHAT_TITLE_AGENT_ID]["resolved"]["model"] is None

    path = f"/api/agents/{CHAT_TITLE_AGENT_ID}"
    assert client.patch(path, json={"config": {"system_prompt": "Custom title rules"}}).status_code == 200
    agent_profiles.ensure_system_agents()
    assert client.get(path).json()["config"]["system_prompt"] == "Custom title rules"
    assert client.patch(path, json={"config": {}}).status_code == 200
    assert (
        client.get(path).json()["config"]["system_prompt"] == SYSTEM_AGENTS[CHAT_TITLE_AGENT_ID].instructions
    )


@pytest.mark.parametrize("agent_id", SYSTEM_AGENTS)
def test_builtin_roles_are_not_chat_or_subagent_targets(client, agent_id):
    assert client.post("/api/chats", json={"agent_id": agent_id}).status_code == 422
    chat_id = client.post("/api/chats", json={}).json()["id"]
    assert client.patch(f"/api/chats/{chat_id}", json={"agent_id": agent_id}).status_code == 422
    assert (
        client.post("/api/agents", json={"name": "Parent", "allowed_subagents": [agent_id]}).status_code
        == 422
    )
    assert client.get(f"/api/agents/{agent_id}/dream").status_code == 404


@pytest.mark.parametrize(
    "config", [{"tools": None}, {"tools": ["workflows_read_run"]}, {"agent_set": "default"}]
)
def test_tool_free_task_has_fixed_access(client, config):
    response = client.patch(f"/api/agents/{CHAT_TITLE_AGENT_ID}", json={"config": config})
    assert response.status_code == 422


async def test_title_writer_uses_settings_with_visibility_off(client, db, live, monkeypatch):
    async def resolve(selection, **kwargs):
        assert selection == "test/title-writer"
        return {
            "primary_model": selection,
            "model_info": {"api": "openai-responses", "reasoning_efforts": ["low"]},
            "fallbacks": [],
        }

    async def model_info(model):
        assert model == "test/title-writer"
        return {"reasoning_efforts": ["low"]}

    from nautionette_backend import catalog

    monkeypatch.setattr(catalog, "model_info", model_info)
    monkeypatch.setattr(model_tiers, "resolve_selection", resolve)
    path = f"/api/agents/{CHAT_TITLE_AGENT_ID}"
    assert (
        client.patch(
            path,
            json={
                "config": {
                    "model": "test/title-writer",
                    "reasoning_effort": "low",
                    "system_prompt": "Name it!",
                }
            },
        ).status_code
        == 200
    )
    assert client.get("/api/agents").json()["agents"] == []

    async def generate(model, prompt, text, **options):
        assert (model, prompt, text) == ("test/title-writer", "Name it!", "Opening message")
        assert options == {"api": "openai-responses", "reasoning_effort": "low"}
        return "Custom title"

    monkeypatch.setattr(live.gateway, "chat_title", generate)
    chat = db.create_chat("New chat", "default", "test/chat")
    assert await chat_titles.rewrite_chat_title(chat["id"], "Opening message", "test/chat", chat["title"])
    assert db.get_chat(chat["id"])["title"] == "Custom title"
