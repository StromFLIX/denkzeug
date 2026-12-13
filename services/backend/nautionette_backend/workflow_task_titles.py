"""Readable workflow task titles without copying webhook payloads into chat previews."""

from __future__ import annotations


def fallback_title(workflow: str | None, agent: str | None = None) -> str:
    if workflow:
        label = " ".join(workflow.replace("_", " ").replace("-", " ").split())
        if label:
            return (label[0].upper() + label[1:])[:120].rstrip()
    return f"Workflow run · {agent}"[:120] if agent else "Workflow run"


def title_input(workflow: str, task: str) -> str:
    # Incident details often follow standing instructions and an output schema.
    if len(task) > 11_800:
        task = task[:5900] + "\n[…]\n" + task[-5895:]
    return f"Workflow: {fallback_title(workflow)}\n\n{task}"
