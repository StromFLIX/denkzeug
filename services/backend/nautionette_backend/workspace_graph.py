"""Semantic map shared by Definition and revision-pinned run views."""

from typing import Any

from nautionette.workspace_definition import Definition, activity_identity
from pydantic import ValidationError


def workspace_map(definition: Definition) -> dict[str, Any]:
    return {
        "steps": [step.model_dump(exclude={"fields"}) for step in definition.steps],
    }


def project_workspace(history: list[dict[str, Any]], graph: dict[str, Any]) -> None:
    snapshot = next((event.get("workspace") for event in history if "workspace" in event), None)
    if not isinstance(snapshot, dict):
        return
    try:
        definition = Definition.model_validate(snapshot.get("definition"))
    except ValidationError:
        return
    revision = snapshot.get("revision")
    if not isinstance(revision, str) or len(revision) != 64:
        return
    graph["workspace"] = {**workspace_map(definition), "revision": revision}
    by_id = {step.id: step for step in definition.steps}
    for node in graph["nodes"]:
        identity = activity_identity(node.get("activity_id") or node.get("workspace_timer"))
        if identity and (step := by_id.get(identity[0])):
            node["step_id"], node["invocation"], node["iteration"] = identity
            if (
                step.kind in {"decision", "transform"}
                and node.get("activity") == "denkzeug_workspace_snapshot"
            ):
                node["category"] = step.kind.capitalize()
            node["title"] = step.title
    hidden = {node["id"] for node in graph["nodes"] if node.get("activity_id") == "dz-workspace-v1"}
    # Preserve the execution graph's paths across the internal snapshot activity.
    edges = graph["edges"]
    for edge in edges:
        if edge["source"] in hidden:
            edge["source"] = "workflow"
    graph["edges"] = [edge for edge in edges if edge["target"] not in hidden]
    graph["nodes"] = [node for node in graph["nodes"] if node["id"] not in hidden]
