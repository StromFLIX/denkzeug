"""Delegation uses real admission/SQL, never a caller-provided identity or ancestry."""

import asyncio
import json
from contextlib import contextmanager

import pytest
from fastapi import HTTPException
from nautionette_backend import chat_outputs, chat_titles, model_tiers, subagents
from nautionette_backend.routers import chats


@pytest.fixture
def scope(client, db, monkeypatch):
    def skip_task(coroutine, **kwargs):
        coroutine.close()

    monkeypatch.setattr(chats, "spawn", skip_task)
    monkeypatch.setattr(chat_titles, "spawn", skip_task)
    child = client.post("/api/agents", json={"name": "Research"}).json()
    root = client.post("/api/agents", json={"name": "Lead", "allowed_subagents": [child["id"]]}).json()
    chat = client.post("/api/chats", json={"agent_id": root["id"], "title": "Delegator"}).json()
    db.accept_chat_message(chat["id"], "Work", "root")
    db.execute(
        "UPDATE chat_turns SET job=? WHERE id='root'",
        (
            json.dumps(
                {
                    "agent_id": root["id"],
                    "agent_name": root["name"],
                    "tools": None,
                }
            ),
        ),
    )
    with chat_outputs.publication_grant(chat["id"], "root") as grant:
        yield {"grant": grant["grant"], "chat": chat, "root": root, "child": child}


def start(client, scope, request="one", **extra):
    return client.post(
        "/api/subagents/call",
        json={
            "grant": scope["grant"],
            "request_id": request,
            "agent_id": scope["child"]["id"],
            "text": "Find facts",
            **extra,
        },
    )


def finish(db, result, text="Facts", error=None):
    db.finish_chat_turn(result["turn_id"], text, {"error": error})


@contextmanager
def child_scope(db, result):
    with chat_outputs.publication_grant(result["chat_id"], result["turn_id"]) as grant:
        yield grant["grant"]


def test_workflow_ancestry_survives_subagent_admission_and_completion(client, db, scope):
    root = {
        "kind": "workflow",
        "relation": "call",
        "workflow": "maintenance",
        "workflow_id": "scheduled-run",
        "trigger": "schedule",
    }
    parent = json.loads(db.one("SELECT job FROM chat_turns WHERE id='root'")["job"])
    db.execute("UPDATE chat_turns SET job=? WHERE id='root'", (json.dumps({**parent, "origin": root}),))
    result = start(client, scope).json()
    job = json.loads(db.one("SELECT job FROM chat_turns WHERE id=?", (result["turn_id"],))["job"])
    assert job["origin"]["kind"] == "agent" and job["origin"]["root"] == root
    assert "scheduled-run" in job["prompt"]
    assert db.chat_snapshot(result["chat_id"])["active_turn"]["origin"] == job["origin"]
    finish(db, result)
    assert all(m["meta"]["origin"]["root"] == root for m in db.list_messages(result["chat_id"]))


def test_allowlist_defaults_validation_and_deletion_cleanup(client, scope):
    assert scope["child"]["allowed_subagents"] == []
    for value in (None, "all", [123], ["missing"]):
        assert client.patch(
            f"/api/agents/{scope['root']['id']}", json={"allowed_subagents": value}
        ).status_code in (404, 422)
    assert client.patch(f"/api/agents/{scope['root']['id']}", json={"description": "Changed"}).json()[
        "allowed_subagents"
    ] == [scope["child"]["id"]]
    client.delete(f"/api/agents/{scope['child']['id']}")
    assert client.get(f"/api/agents/{scope['root']['id']}").json()["allowed_subagents"] == []


def test_subagent_listing_is_text_only_even_with_full_descriptions(client, db, scope):
    description, image = "Research the topic. " * 40, "data:image/webp;base64,IMAGE"
    db.execute(
        "UPDATE agent_profiles SET description=?, image=? WHERE id=?",
        (description, image, scope["child"]["id"]),
    )
    body = {"grant": scope["grant"]}
    compact = client.post("/api/subagents/list", json=body).json()
    full = client.post("/api/subagents/list", json={**body, "compact": False}).json()
    assert compact["agents"] == [
        {"id": scope["child"]["id"], "name": "Research", "description": description[:239] + "…"}
    ]
    assert full["agents"] == [{"id": scope["child"]["id"], "name": "Research", "description": description}]
    assert compact["limits"] == full["limits"]
    assert image not in json.dumps(full)


def test_roundtrip_idempotence_sender_wait_and_continuation(client, db, scope):
    listed = client.post("/api/subagents/list", json={"grant": scope["grant"]}).json()
    assert [agent["id"] for agent in listed["agents"]] == [scope["child"]["id"]]
    first = start(client, scope)
    assert first.status_code == 200, first.text
    result = first.json()
    assert result["state"] == "running" and result["depth"] == 1
    child_chat = db.get_chat(result["chat_id"])
    assert child_chat["delegated_parent_chat_id"] == scope["chat"]["id"]
    assert child_chat["parent_chat_id"] is None  # not a human branch
    assert child_chat["title"] == "Find facts"
    assert child_chat["title_state"] == "provisional"
    assert start(client, scope).json()["id"] == result["id"]
    assert start(client, scope, text="Different").status_code == 409
    assert db.one("SELECT COUNT(*) AS n FROM agent_calls")["n"] == 1
    job = json.loads(db.one("SELECT job FROM chat_turns WHERE id=?", (result["turn_id"],))["job"])
    assert job["delegation"] == result["id"] and job["agent_id"] == scope["child"]["id"]
    messages = db.list_messages(result["chat_id"])
    assert messages[0]["meta"]["sender_agent"]["name"] == "Lead"
    assert messages[0]["meta"]["sender_agent"]["chat_id"] == scope["chat"]["id"]
    assert scope["grant"] not in json.dumps(job)
    poll = {"grant": scope["grant"], "call_id": result["id"], "timeout_seconds": 0}
    assert client.post("/api/subagents/wait", json=poll).json()["state"] == "running"
    assert start(client, scope, "busy", chat_id=result["chat_id"]).status_code == 409
    finish(db, result)
    answer = client.post("/api/subagents/wait", json=poll).json()
    assert answer["ok"] and answer["text"] == "Facts"
    assert db.list_messages(result["chat_id"])[-1]["meta"]["sender_agent"]["name"] == "Research"
    continued = start(client, scope, "continue", chat_id=result["chat_id"])
    assert continued.status_code == 200, continued.text
    assert continued.json()["chat_id"] == result["chat_id"]
    assert continued.json()["id"] != result["id"]


def set_root_tools(db, tools):
    job = json.loads(db.one("SELECT job FROM chat_turns WHERE id='root'")["job"])
    db.execute("UPDATE chat_turns SET job=? WHERE id='root'", (json.dumps({**job, "tools": tools}),))


def child_job(db, result):
    return json.loads(db.one("SELECT job FROM chat_turns WHERE id=?", (result["turn_id"],))["job"])


@pytest.mark.parametrize(
    "caller,target,expected",
    [
        (None, None, None),
        (None, ["target_only"], ["target_only"]),
        (["call_subagent", "caller_only"], None, ["call_subagent", "caller_only"]),
        (["call_subagent", "shared", "caller_only"], ["shared", "target_only"], ["shared"]),
        (["call_subagent"], [], []),
    ],
)
def test_omitting_tools_intersects_caller_and_target(client, db, scope, caller, target, expected):
    set_root_tools(db, caller)
    assert client.patch(f"/api/agents/{scope['child']['id']}", json={"config": {"tools": target}}).is_success
    response = start(client, scope)
    assert response.is_success, response.text
    assert child_job(db, response.json())["tools"] == expected
    assert db.get_chat(response.json()["chat_id"])["tools"] == target


def test_tools_cannot_expand_either_selection_or_reappear_through_nesting(client, db, scope):
    caller = ["call_subagent", "shared", "caller_only"]
    target = ["call_subagent", "shared", "target_only"]
    set_root_tools(db, caller)
    assert client.patch(
        f"/api/agents/{scope['child']['id']}",
        json={"config": {"tools": target}, "allowed_subagents": [scope["child"]["id"]]},
    ).is_success
    for name in ("caller_only", "target_only"):
        response = start(client, scope, name, tools=[name])
        assert response.status_code == 403 and name in response.json()["detail"]
    response = start(client, scope, tools=["call_subagent", "call_subagent"])
    assert response.is_success, response.text
    child = response.json()
    assert child_job(db, child)["tools"] == ["call_subagent"]
    assert start(client, scope, tools=["call_subagent"]).json()["id"] == child["id"]
    assert start(client, scope, tools=[]).status_code == 409
    with child_scope(db, child) as grant:
        nested = {**scope, "grant": grant}
        assert start(client, nested, "expand", tools=["shared"]).status_code == 403
        assert child_job(db, start(client, nested, "inherit").json())["tools"] == ["call_subagent"]
        assert child_job(db, start(client, nested, "empty", tools=[]).json())["tools"] == []


def test_overrides_apply_only_to_one_turn_including_continuations(client, db, scope, monkeypatch):
    async def model_info(model):
        return {
            "test/default": {"id": model, "reasoning_efforts": ["low"]},
            "test/alternate": {"id": model, "reasoning_efforts": ["high"], "api": "openai-completions"},
        }.get(model, {})

    monkeypatch.setattr(chats.catalog, "model_info", model_info)
    assert client.patch(
        f"/api/agents/{scope['child']['id']}",
        json={"config": {"model": "test/default", "reasoning_effort": "low", "tools": ["shared"]}},
    ).is_success
    assert start(client, scope, "unknown", model="test/unknown").status_code == 422
    assert start(client, scope, "invalid", model=" ").status_code == 422
    assert start(client, scope, "invalid", tools="shared").status_code == 422
    response = start(client, scope, model="test/alternate", tools=[])
    assert response.is_success, response.text
    child = response.json()
    job = child_job(db, child)
    assert job["model"] == "test/alternate" and job["reasoning_effort"] is None and job["tools"] == []
    assert job["model_api"] == "openai-completions"
    assert start(client, scope, model="test/alternate", tools=[]).json()["id"] == child["id"]
    assert start(client, scope, model="test/default", tools=[]).status_code == 409
    chat = db.get_chat(child["chat_id"])
    assert chat["model"] == "test/default" and chat["reasoning_effort"] == "low"
    assert chat["tools"] == ["shared"]
    assert not chat["agent_customized"]
    finish(db, child)
    resumed = start(client, scope, "continue", chat_id=chat["id"])
    assert resumed.is_success, resumed.text
    job = child_job(db, resumed.json())
    assert job["model"] == "test/default" and job["reasoning_effort"] == "low" and job["tools"] == ["shared"]
    finish(db, resumed.json())
    args = {"chat_id": chat["id"], "model": "test/alternate", "tools": []}
    rejected = start(client, scope, "unsupported-effort", **args, reasoning_effort="low")
    assert rejected.status_code == 422 and "not advertised" in rejected.json()["detail"]
    assert len(db.list_messages(chat["id"])) == 4
    overridden = start(client, scope, "override-again", **args, reasoning_effort="high")
    assert overridden.is_success, overridden.text
    job = child_job(db, overridden.json())
    assert job["model"] == "test/alternate" and job["reasoning_effort"] == "high" and job["tools"] == []


def test_reasoning_only_override_distinguishes_omission_and_provider_default(client, db, scope, monkeypatch):
    async def model_info(model):
        return {"id": model, "reasoning_efforts": ["none", "low", "high"]}

    monkeypatch.setattr(chats.catalog, "model_info", model_info)
    url = f"/api/agents/{scope['child']['id']}"
    assert client.patch(url, json={"config": {"reasoning_effort": "low"}}).is_success
    for invalid in ("", "off", "HIGH", [], False):
        assert start(client, scope, reasoning_effort=invalid).status_code == 422
    assert db.one("SELECT COUNT(*) AS n FROM agent_calls")["n"] == 0

    override = start(client, scope, reasoning_effort="none")
    assert override.is_success, override.text
    child = override.json()
    assert child_job(db, child)["reasoning_effort"] == "none"
    assert start(client, scope, reasoning_effort="none").json()["id"] == child["id"]
    assert start(client, scope, reasoning_effort="high").status_code == 409
    assert start(client, scope).status_code == 409
    finish(db, child)

    args = {"chat_id": child["chat_id"]}
    use_default = start(client, scope, "default", **args, reasoning_effort=None)
    assert use_default.is_success, use_default.text
    assert child_job(db, use_default.json())["reasoning_effort"] is None
    assert (
        start(client, scope, "default", **args, reasoning_effort=None).json()["id"]
        == use_default.json()["id"]
    )
    assert start(client, scope, "default", **args).status_code == 409
    finish(db, use_default.json())
    inherited = start(client, scope, "inherit", **args)
    assert inherited.is_success, inherited.text
    assert child_job(db, inherited.json())["reasoning_effort"] == "low"
    assert db.get_chat(child["chat_id"])["reasoning_effort"] == "low"
    assert client.get(url).json()["config"]["reasoning_effort"] == "low"


@pytest.mark.parametrize(
    "effort,expected", [("high", "test/primary"), ("low", "test/fallback"), ("max", None)]
)
def test_sticky_route_does_not_silently_drop_explicit_reasoning(
    client, db, scope, monkeypatch, effort, expected
):
    async def resolve(selection):
        return {
            "requested": selection,
            "is_tier": True,
            "integration": "test",
            "tier": "smart",
            "primary_model": "test/primary",
            "model_info": {"id": "test/primary", "reasoning_efforts": ["low", "high"]},
            "fallbacks": [{"id": "test/fallback", "name": "Fallback", "reasoning_efforts": ["low"]}],
        }

    monkeypatch.setattr(model_tiers, "resolve_selection", resolve)
    monkeypatch.setattr(model_tiers, "sticky_failover_model", lambda *_: "test/fallback")
    response = start(client, scope, model="tier:test:smart", reasoning_effort=effort)
    if expected is None:
        assert response.status_code == 422 and "not advertised" in response.json()["detail"]
        assert db.one("SELECT COUNT(*) AS n FROM chat_turns")["n"] == 1
    else:
        assert response.is_success, response.text
        job = child_job(db, response.json())
        assert job["model"] == expected and job["reasoning_effort"] == effort
        assert job["model_tier"]["sticky_failover"] == (expected == "test/fallback")


def test_scope_cannot_be_forged_and_group_can_be_disabled(client, db, scope):
    assert client.post("/api/subagents/list", json={"grant": "x" * 40}).status_code == 401
    assert start(client, scope, agent_id=scope["root"]["id"]).status_code == 403
    assert start(client, scope, chat_id=scope["chat"]["id"]).status_code == 403
    assert start(client, scope, root_turn_id="forged").status_code == 422
    db.execute(
        "UPDATE chat_turns SET job=? WHERE id='root'",
        (
            json.dumps(
                {
                    "agent_id": scope["root"]["id"],
                    "tools": [],
                }
            ),
        ),
    )
    assert start(client, scope).status_code == 403
    assert client.post("/api/subagents/list", json={"grant": scope["grant"]}).status_code == 403


def test_width_counts_finished_calls_and_parallel_spans_whole_tree(client, db, scope):
    client.put("/api/settings", json={"subagent_max_parallel": 1, "subagent_max_width": 2})
    first = start(client, scope).json()
    assert "parallel" in start(client, scope, "two").json()["detail"]
    finish(db, first)
    second = start(client, scope, "two").json()
    finish(db, second)
    assert "width" in start(client, scope, "three").json()["detail"]
    assert start(client, scope).json()["id"] == first["id"]  # retries don't consume width


def test_nested_depth_parallel_and_default_empty_allowlist(client, db, scope):
    client.put("/api/settings", json={"subagent_max_depth": 2, "subagent_max_parallel": 2})
    first = start(client, scope).json()
    with child_scope(db, first) as grant:
        payload = {"grant": grant, "request_id": "nested", "agent_id": scope["child"]["id"], "text": "Again"}
        assert client.post("/api/subagents/call", json=payload).status_code == 403
        client.patch(
            f"/api/agents/{scope['child']['id']}", json={"allowed_subagents": [scope["child"]["id"]]}
        )
        second = client.post("/api/subagents/call", json=payload)
        assert second.status_code == 200, second.text
        assert second.json()["depth"] == 2
        assert db.get_chat(second.json()["chat_id"])["delegated_parent_chat_id"] == first["chat_id"]
        # A recent nested child retains its older ancestors and siblings,
        # even when the ordinary recent-chat page would contain just one row.
        db.execute("UPDATE chats SET last_activity_at=1")
        db.execute("UPDATE chats SET last_activity_at=100 WHERE id=?", (second.json()["chat_id"],))
        assert {chat["id"] for chat in db.list_chats(limit=1)} == {
            scope["chat"]["id"],
            first["chat_id"],
            second.json()["chat_id"],
        }
        assert "parallel" in start(client, scope, "sibling").json()["detail"]
        with child_scope(db, second.json()) as grandchild:
            payload.update(grant=grandchild, request_id="too-deep")
            assert "depth" in client.post("/api/subagents/call", json=payload).json()["detail"]


def test_stop_and_failures_propagate_but_normal_parent_completion_does_not(client, db, scope):
    first = start(client, scope).json()
    db.finish_chat_turn("root", "Launched asynchronously", {})
    assert not subagents.ancestor_stopped(first["turn_id"])
    db.execute("UPDATE chat_turns SET stop_requested=1 WHERE id='root'")
    assert subagents.ancestor_stopped(first["turn_id"])
    with child_scope(db, first) as grant:
        assert client.post("/api/subagents/list", json={"grant": grant}).status_code == 409


@pytest.mark.parametrize(
    "key,ceiling", [("subagent_max_depth", 10), ("subagent_max_width", 100), ("subagent_max_parallel", 100)]
)
def test_limits_are_strict_global_settings(client, key, ceiling):
    for value in (-1, ceiling + 1, True, 1.5, "2"):
        response = client.put("/api/settings", json={key: value, "default_agent_set": "changed"})
        assert response.status_code == 422
        assert client.get("/api/settings").json()["settings"]["default_agent_set"] == "default"
    assert client.put("/api/settings", json={key: 0}).json()["settings"][key] == 0


@pytest.mark.asyncio
async def test_concurrent_admission_is_serialized_and_wait_really_waits(client, db, scope):
    db.set_setting("subagent_max_parallel", 1)
    results = await asyncio.gather(
        subagents.start(scope["grant"], "a", scope["child"]["id"], "First", None),
        subagents.start(scope["grant"], "b", scope["child"]["id"], "Second", None),
        return_exceptions=True,
    )
    accepted = next(result for result in results if isinstance(result, dict))
    rejected = next(result for result in results if isinstance(result, HTTPException))
    assert rejected.status_code == 409
    waiting = asyncio.create_task(subagents.wait(scope["grant"], accepted["id"], 2))
    await asyncio.sleep(0.01)
    assert not waiting.done()
    finish(db, accepted, error="Child failed")
    result = await waiting
    assert not result["ok"] and result["error"] == "Child failed"


def test_lowering_limits_and_revoking_access_take_effect(client, db, scope):
    first = start(client, scope).json()
    finish(db, first)
    client.put("/api/settings", json={"subagent_max_parallel": 0})
    assert start(client, scope, "disabled").status_code == 409
    client.patch(f"/api/agents/{scope['root']['id']}", json={"allowed_subagents": []})
    assert start(client, scope, "revoked").status_code == 403


def test_access_is_rechecked_after_discovery_before_accepting(client, db, scope, monkeypatch):
    original = chats.catalog.model_info

    async def revoke_during_discovery(model):
        info = await original(model)
        db.execute("UPDATE agent_profiles SET allowed_subagents='[]' WHERE id=?", (scope["root"]["id"],))
        return info

    monkeypatch.setattr(chats.catalog, "model_info", revoke_during_discovery)
    response = start(client, scope)
    assert response.status_code == 403
    assert db.one("SELECT COUNT(*) AS n FROM chat_turns")["n"] == 1
    call = db.one("SELECT * FROM agent_calls")
    assert call["error"] == "Subagent access was revoked"
    assert "Find facts" not in call["request_hash"]


def test_target_tool_ceiling_cannot_change_during_discovery(client, db, scope, monkeypatch):
    child = start(client, scope).json()
    finish(db, child)
    original = chats.catalog.model_info

    async def narrow_during_discovery(model):
        info = await original(model)
        # A chat can be reset to a new profile configuration without becoming customized.
        db.execute("UPDATE chats SET tools='[]' WHERE id=?", (child["chat_id"],))
        return info

    monkeypatch.setattr(chats.catalog, "model_info", narrow_during_discovery)
    response = start(client, scope, "race", chat_id=child["chat_id"], tools=["shared"])
    assert response.status_code == 409
    assert "configuration changed" in response.json()["detail"]
    assert db.one("SELECT COUNT(*) AS n FROM chat_turns")["n"] == 2


@pytest.mark.asyncio
async def test_child_executes_normal_pipeline_and_keeps_snapshot_identity(
    client, db, scope, backend, monkeypatch
):
    from nautionette_backend import conversations, main

    async def model_info(model):
        return {"id": model, "supports_reasoning": True, "reasoning_efforts": ["low", "high"]}

    monkeypatch.setattr(chats.catalog, "model_info", model_info)
    call = await main.backend_mcp.call(
        "call_subagent",
        {
            "body": {
                "grant": scope["grant"],
                "request_id": "one",
                "agent_id": scope["child"]["id"],
                "text": "Find facts",
                "reasoning_effort": "high",
            }
        },
    )
    assert not call.is_error, call.content
    first = json.loads(call.content[0].text)
    client.patch(f"/api/agents/{scope['child']['id']}", json={"name": "Renamed"})
    job = json.loads(db.one("SELECT job FROM chat_turns WHERE id=?", (first["turn_id"],))["job"])
    await conversations.run_turn(first["turn_id"], first["chat_id"], job)
    result = await subagents.wait(scope["grant"], first["id"], 0)
    assert result["state"] == "completed" and result["ok"] and result["text"] == "hello"
    answer = db.list_messages(first["chat_id"])[-1]
    assert answer["meta"]["sender_agent"]["name"] == "Research"
    assert (first["chat_id"], first["turn_id"]) in backend.broker.cleanups
    assert "not a new message from the human user" in backend.broker.jobs[-1]["prompt"]
    assert backend.broker.jobs[-1]["origin"]["agent_name"] == "Lead"
    assert backend.broker.jobs[-1]["reasoning_effort"] == "high"
    assert backend.broker.jobs[-1]["model_reasoning"]["efforts"] == ["low", "high"]
    assert answer["meta"]["origin"]["kind"] == "agent"


def test_uncertain_admission_is_not_replayed(client, db, scope):
    first = start(client, scope).json()
    db.execute("DELETE FROM chat_turns WHERE id=?", (first["turn_id"],))
    replay = start(client, scope).json()
    assert replay["state"] == "unavailable" and replay["id"] == first["id"]
    assert db.one("SELECT COUNT(*) AS n FROM agent_calls")["n"] == 1
