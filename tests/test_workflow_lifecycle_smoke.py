"""The staging probe touches only its UUID resources and never calls a model."""

import pytest
from nautionette import input_problems
from nautionette_workflow_mcp.validate import run_checks

from scripts import check_workflow_lifecycle as smoke


class API:
    def __init__(self, environment="staging", lost_start=False):
        self.environment = environment
        self.lost_start = lost_start
        self.calls = []
        self.settings = {"disabled": False, "chat_id": None}
        self.schedule = None
        self.inputs = None
        self.manifest = None
        self.files = {}
        self.revision = "a" * 64
        self.saw_draft = False

    def call(self, path, method="GET", body=None, expected=200):
        self.calls.append((path, method, body))
        if path == "/api/system":
            return {"environment": self.environment}
        if path == "/api/workflows":
            return {"workflows": []}
        if path.endswith("/deploy"):
            name = path.split("/")[3]
            assert name.startswith("lifecycle_smoke_")
            self.files = body["files"]
            checked = run_checks(name, body["code"], self.files)
            assert checked["valid"], checked
            self.manifest = checked["manifest"]
            assert 'ws.activity("collect", "mcp_call"' in body["code"]
            assert '"backend_list_chat_sessions"' in body["code"]
            assert '"workflow.progress"' in body["code"]
            assert "agent_call" not in body["code"]
            return {"ready": True}
        if path.endswith("/schedule"):
            if expected == 409:
                assert self.settings["disabled"]
                return None
            self.schedule = {**body, "paused": False} if method == "POST" else None
        elif path.endswith("/settings"):
            self.settings.update(body)
            self.schedule["paused"] = body["disabled"]
        elif path.endswith("/run"):
            if expected == 400:
                assert input_problems(self.manifest["inputs"], body["input"])
                return None
            if expected == 409:
                assert self.settings["disabled"]
                return None
            if self.lost_start:
                raise RuntimeError("Reply lost")
            if self.revision.startswith("b"):
                return {"workflow_id": "new-run"}
            self.inputs = body["input"]
            self.settings["chat_id"] = "owned-chat"
            return {"workflow_id": "owned-run"}
        elif path == "/api/runs/owned-run":
            return {
                "run": {
                    "status": "completed" if self.saw_draft else "running",
                    "input": self.inputs,
                    "result": {"bundle_check": 42} if self.saw_draft else None,
                },
                "statistics": {
                    "tools": [
                        {"name": name, "source": "workflow", "calls": 1, "completed": 1}
                        for name in (
                            "backend_list_chat_sessions",
                            "backend_search_chats",
                            "workflows_list_runs",
                        )
                    ]
                },
            }
        elif path.endswith("/workspace"):
            assert body["revision"] == self.revision
            if body.get("publish"):
                self.revision = "b" * 64
                return {"ready": True}
            return {"diff": "+Configured result", "revision": "b" * 64}
        elif path.endswith("/graph?inspection=true"):
            if "/new-run/" in path:
                return {
                    "nodes": [{"run_id": "segment"}, {"id": "event-5", "step_id": "result"}],
                    "workspace": {"revision": self.revision},
                }
            return {
                "workspace": {"revision": "a" * 64},
                "nodes": [{"step_id": "collect", "invocation": i, "iteration": [i]} for i in (1, 2, 3)]
                + [{"step_id": "wait", "kind": "timer"}],
            }
        elif path == "/api/runs/new-run":
            return {
                "run": {"status": "completed", "result": {"summary": "Configured result", "bundle_check": 42}}
            }
        elif path == "/api/runs/new-run/steps/event-5?run_id=segment":
            return {"result": {"value": {"summary": "Configured result"}}}
        elif path == "/api/chats/owned-chat" and method == "GET":
            if not self.saw_draft:
                self.saw_draft = True
                return {
                    "messages": [
                        {
                            "content": "Workflow smoke draft",
                            "meta": {
                                "origin": {"relation": "progress"},
                                "workflow_attempt": {"root_id": "owned-run", "status": "running"},
                            },
                        }
                    ]
                }
            return {
                "messages": [
                    {
                        "meta": {
                            "run": {"workflow_id": "owned-run"},
                            "workflow_attempt": {"root_id": "owned-run", "status": "completed"},
                            "origin": {
                                "relation": "result",
                                "workflow_id": "owned-run",
                            },
                        }
                    }
                ]
            }
        return {
            "settings": dict(self.settings),
            "schedule": self.schedule,
            "workspace": {"revision": self.revision},
            "files": self.files,
        }


def test_probe_checks_disable_reenable_and_delivery_and_cleans_only_its_resources(monkeypatch):
    monkeypatch.setattr(smoke.time, "sleep", lambda seconds: None)
    api = API()
    smoke.check(api)
    assert api.saw_draft
    assert api.calls[-2][:2] == ("/api/chats/owned-chat", "DELETE")
    assert api.calls[-1][1] == "DELETE"
    assert api.calls[-1][0].startswith("/api/workflows/lifecycle_smoke_")
    assert (
        len([c for c in api.calls if c[0].endswith("/run")]) == 4
    )  # disabled, invalid enum, original and configured
    assert api.inputs == {"mode": "preview", "zero": 0, "notes": None, "label": "", "silent": False}


def test_probe_refuses_production_before_any_mutation():
    api = API(environment="production")
    with pytest.raises(RuntimeError, match="non-staging"):
        smoke.check(api)
    assert api.calls == [("/api/system", "GET", None)]


def test_probe_never_retries_an_ambiguous_start():
    api = API(lost_start=True)
    with pytest.raises(RuntimeError, match="Reply lost"):
        smoke.check(api)
    assert len([c for c in api.calls if c[0].endswith("/run")]) == 3  # disabled, invalid enum, one lost reply
