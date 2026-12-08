"""Staging-only, deterministic control/delivery smoke; no model or external effects."""

import json
import time
import uuid
from collections import Counter
from datetime import UTC, datetime, timedelta

from scripts.smoke_api import API


def check(api):
    if api.call("/api/system").get("environment") != "staging":
        raise RuntimeError("Workflow lifecycle smoke refuses non-staging environments")
    name = "lifecycle_smoke_" + uuid.uuid4().hex
    path = "/api/workflows/" + name
    if any(item["name"] == name for item in api.call("/api/workflows")["workflows"]):
        raise RuntimeError("Disposable workflow name already exists; refusing to overwrite")
    code = """from datetime import timedelta
from temporalio import workflow
from temporalio.common import RetryPolicy
from nautionette.workspace import Workspace
from .activities import add_one
ACTIVITIES = [add_one]
WORKSPACE = {"steps": [{"id":"collect", "kind":"group", "title":"Check scoped tools"},
 {"id":"wait", "kind":"timer", "title":"Wait briefly", "after":["collect"]},
 {"id":"result", "kind":"transform", "title":"Prepare result", "after":["wait"],
 "fields":{"label":{"type":"string", "title":"Result label"}}}]}
WORKSPACE_OVERRIDES = {}
MANIFEST = {"schema":1,"name":"__NAME__","title":"Disposable workflow lifecycle smoke",
 "inputs":{"type":"object","properties":{"silent":{"type":"boolean"},
 "mode":{"type":"string","enum":["preview","publish"]},"zero":{"type":"integer"},
 "notes":{"type":["string","null"]},"label":{"type":"string"}},"additionalProperties":False},
 "outputs":{"type":"object"},"timeout_minutes":2}
@workflow.defn(name="__NAME__")
class LifecycleSmoke:
 @workflow.run
 async def run(self, params: dict) -> dict:
  ws = await Workspace.open(WORKSPACE, WORKSPACE_OVERRIDES, params, globals().get("__denkzeug_revision__"))
  for i, tool in enumerate(("backend_list_chat_sessions", "backend_search_chats", "workflows_list_runs"), 1):
   with ws.iteration(i):
    answer = await ws.activity("collect", "mcp_call", {"tool":tool,"arguments":{"limit":1}},
     start_to_close_timeout=timedelta(seconds=30), retry_policy=RetryPolicy(maximum_attempts=1))
   if not answer.get("ok") or not isinstance(answer.get("json"), dict):
    raise ValueError("Scoped MCP lifecycle check failed")
  if not params.get("silent", False):
   progress = await workflow.execute_activity("emit_event", {"kind":"workflow.progress",
    "payload":{"markdown":"Workflow smoke draft"}}, start_to_close_timeout=timedelta(seconds=30))
   if not progress.get("ok"):
    raise ValueError("Workflow progress was not accepted")
  await ws.sleep("wait", 8 if not params.get("silent", False) else 0.05)
  label = ws.value("result", "label", "Lifecycle delivery verified")
  await ws.observe("result", {"label": label}, {"summary": label})
  check = await workflow.execute_activity(add_one, 41, start_to_close_timeout=timedelta(seconds=10))
  return {"summary":label, "notify":not params.get("silent",False), "bundle_check":check}
""".replace("__NAME__", name)
    files = {
        "activities.py": f'''from temporalio import activity
from .helpers.math import INCREMENT
@activity.defn(name="{name}.add_one")
async def add_one(value: int) -> int:
    return value + INCREMENT
''',
        "helpers/math.py": "INCREMENT = 1\n",
    }
    created = False
    chat_id = None
    try:
        created = True  # Reconcile/cleanup only this UUID after an ambiguous reply.
        deployed = api.call(path + "/deploy", "POST", {"code": code, "files": files})
        if not deployed.get("ready"):
            raise RuntimeError("Disposable workflow worker not ready")
        # Never schedule near the test window; even an unintended start is pure code.
        at = (datetime.now(UTC) + timedelta(hours=12)).strftime("%H:%M")
        definition = {"frequency": "daily", "at": at, "timezone": "UTC", "input": {"silent": True}}
        api.call(path + "/schedule", "POST", definition)
        api.call(path + "/settings", "PATCH", {"disabled": True})
        disabled = api.call(path)
        if not disabled["settings"]["disabled"] or not disabled["schedule"]["paused"]:
            raise RuntimeError("Disabled workflow still has an active schedule")
        api.call(path + "/run", "POST", {}, expected=409)
        api.call(path + "/schedule", "POST", definition, expected=409)
        api.call(path + "/settings", "PATCH", {"disabled": False})
        enabled = api.call(path)
        if enabled["schedule"]["paused"] or any(
            enabled["schedule"].get(key) != value for key, value in definition.items()
        ):
            raise RuntimeError("Re-enabling changed the schedule recurrence or inputs")
        api.call(path + "/schedule", "DELETE")
        # A lost start reply is never retried. The disposable workflow is pure code.
        api.call(path + "/run", "POST", {"input": {"mode": "invalid"}}, expected=400)
        inputs = {"mode": "preview", "zero": 0, "notes": None, "label": "", "silent": False}
        run_id = api.call(path + "/run", "POST", {"input": inputs})["workflow_id"]
        saw_live_draft = False
        for _ in range(60):
            info = api.call("/api/runs/" + run_id)
            status = (info.get("run") or {}).get("status")
            current = api.call(path)
            chat_id = current["settings"].get("chat_id")
            if status == "running" and chat_id and not saw_live_draft:
                live = api.call("/api/chats/" + chat_id)
                saw_live_draft = any(
                    m.get("meta", {}).get("origin", {}).get("relation") == "progress"
                    and m["meta"].get("workflow_attempt", {}).get("root_id") == run_id
                    and m["meta"]["workflow_attempt"]["status"] == "running"
                    and m["content"] == "Workflow smoke draft"
                    for m in live["messages"]
                )
            if status == "completed" and chat_id:
                if info["run"].get("input") != inputs:
                    raise RuntimeError("Typed workflow inputs did not survive the run admission path")
                if current.get("files") != files or info["run"]["result"].get("bundle_check") != 42:
                    raise RuntimeError("Bundle sources or custom activity did not survive deployment")
                calls = [
                    row
                    for row in info.get("statistics", {}).get("tools", [])
                    if row.get("source") == "workflow"
                ]
                expected = Counter(
                    {
                        name: 1
                        for name in (
                            "backend_list_chat_sessions",
                            "backend_search_chats",
                            "workflows_list_runs",
                        )
                    }
                )
                if Counter({row["name"]: row.get("completed", 0) for row in calls}) != expected or any(
                    row.get("calls") != 1 for row in calls
                ):
                    raise RuntimeError("Scoped MCP calls were not completed exactly once")
                snapshot = api.call("/api/chats/" + chat_id)
                replies = [
                    m
                    for m in snapshot["messages"]
                    if m.get("meta", {}).get("run", {}).get("workflow_id") == run_id
                ]
                if len(replies) == 1:
                    origin = replies[0]["meta"]["origin"]
                    if origin.get("relation") != "result" or origin.get("workflow_id") != run_id:
                        raise RuntimeError("Delivered workflow provenance mismatch")
                    activity = replies[0]["meta"].get("workflow_attempt", {})
                    if activity.get("root_id") != run_id or activity.get("status") != "completed":
                        raise RuntimeError("Delivered result lost its chat execution grouping")
                    if not saw_live_draft or any(
                        m.get("meta", {}).get("origin", {}).get("relation") == "progress"
                        for m in snapshot["messages"]
                    ):
                        raise RuntimeError("Chat did not show and retire the workflow draft")
                    break
            if status in {"failed", "timed_out", "terminated", "canceled"}:
                raise RuntimeError("Disposable workflow did not complete successfully")
            time.sleep(2)
        else:
            raise RuntimeError("Workflow result was not delivered to its chat")
        first = api.call(f"/api/runs/{run_id}/graph?inspection=true")
        old_revision = enabled["workspace"]["revision"]
        if first.get("workspace", {}).get("revision") != old_revision:
            raise RuntimeError("Worker revision does not match the recorded workflow map")
        invocations = [node for node in first["nodes"] if node.get("step_id") == "collect"]
        if [node["invocation"] for node in invocations] != [1, 2, 3] or [
            node["iteration"] for node in invocations
        ] != [[1], [2], [3]]:
            raise RuntimeError("Repeated activities were not matched to their step and iteration")
        if not any(node.get("step_id") == "wait" and node["kind"] == "timer" for node in first["nodes"]):
            raise RuntimeError("Timer was not matched to its logical step")
        change = {
            "revision": old_revision,
            "values": {"result": {"label": {"source": "literal", "value": "Configured result"}}},
        }
        preview = api.call(path + "/workspace", "POST", change)
        if "Configured result" not in preview.get("diff", ""):
            raise RuntimeError("Workspace diff does not show the proposed value")
        saved = api.call(path + "/workspace", "POST", {**change, "publish": True})
        if not saved.get("ready"):
            raise RuntimeError("Configured workflow worker not ready")
        new_run = api.call(path + "/run", "POST", {"input": {"silent": True}})["workflow_id"]
        for _ in range(45):
            current = api.call("/api/runs/" + new_run)
            if (current.get("run") or {}).get("status") in {"completed", "failed", "timed_out", "terminated"}:
                break
            time.sleep(2)
        if (
            current["run"]["status"] != "completed"
            or current["run"]["result"]["summary"] != "Configured result"
            or current["run"]["result"].get("bundle_check") != 42
        ):
            raise RuntimeError("Configured value did not reach the next run")
        latest = api.call(f"/api/runs/{new_run}/graph?inspection=true")
        if latest.get("workspace", {}).get("revision") != preview["revision"]:
            raise RuntimeError("New run did not pin the published revision")
        retained = api.call(f"/api/runs/{run_id}/graph?inspection=true")
        if retained["workspace"]["revision"] != old_revision:
            raise RuntimeError("Publishing changed the historical run map")
        node = next(node for node in latest["nodes"] if node.get("step_id") == "result")
        segment = latest["nodes"][0]["run_id"]
        data = api.call(f"/api/runs/{new_run}/steps/{node['id']}?run_id={segment}")
        if data.get("result", {}).get("value") != {"summary": "Configured result"}:
            raise RuntimeError("Step inspector did not return recorded output")
        print(
            json.dumps(
                {
                    "workflow_lifecycle_smoke": "passed",
                    "schedule_control": "verified",
                    "chat_delivery": "verified",
                    "live_chat_draft": "verified",
                    "typed_input_admission": "verified",
                    "scoped_first_party_mcp": "verified",
                    "workspace_revision_and_execution": "verified",
                    "workflow_bundle_and_custom_activity": "verified",
                }
            )
        )
    finally:
        if created:
            # Never enumerate/delete arbitrary chats or edit existing workflows.
            if not chat_id:
                chat_id = api.call(path)["settings"].get("chat_id")
            if chat_id:
                api.call("/api/chats/" + chat_id, "DELETE")
            api.call(path, "DELETE")


if __name__ == "__main__":
    with API() as api:
        check(api)
