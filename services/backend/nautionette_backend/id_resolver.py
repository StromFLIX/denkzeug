"""O(1) prefix-routed lookup for self-identifying Denkzeug entity IDs.

Every lookup enforces the caller's live account boundary so members can only
resolve resources they own or have explicit access to, while administrators can
resolve across accounts for operational triage.
"""

from __future__ import annotations

import re
from typing import Any
from urllib.parse import quote

from nautionette.ids import PREFIX_KINDS, parse_prefix

from . import access
from .auth_store import store as auth_store
from .db import db
from .schedules import schedule_workflow_name

_LEGACY_HEX_RE = re.compile(r"^[a-f0-9]{12}$|^[a-f0-9]{32}$")
_LEGACY_RUN_RE = re.compile(r"^[a-z][a-z0-9_]{2,63}-(?:scheduled|\d{9,12}-[a-f0-9]{6})$")


def _is_admin() -> bool:
    who = access.principal()
    return who is None or who.role == "admin"


def _can_access_owner(owner_user_id: str | None) -> bool:
    if _is_admin():
        return True
    human = access.human_id()
    if human is None:
        return True
    return owner_user_id == human


def _hit(
    *,
    kind: str,
    prefix: str | None,
    entity_id: str,
    title: str,
    subtitle: str,
    route: str,
    owner_user_id: str | None = None,
    metadata: dict[str, Any] | None = None,
) -> dict[str, Any]:
    result: dict[str, Any] = {
        "kind": kind,
        "prefix": prefix,
        "id": entity_id,
        "title": title,
        "subtitle": subtitle,
        "route": route,
        "metadata": metadata or {},
    }
    if _is_admin() and owner_user_id:
        result["owner_user_id"] = owner_user_id
    return result


def _resolve_chat(chat_id: str, prefix: str | None) -> dict[str, Any] | None:
    row = db.one(
        "SELECT id, title, agent_name, model, owner_user_id, updated_at FROM chats WHERE id = ?",
        (chat_id,),
    )
    if not row or not _can_access_owner(row.get("owner_user_id")):
        return None
    parts = [part for part in (row.get("agent_name"), row.get("model"), row["id"]) if part]
    return _hit(
        kind="chat",
        prefix=prefix,
        entity_id=row["id"],
        title=row.get("title") or "Untitled chat",
        subtitle=" · ".join(parts),
        route=f"/chats/{quote(row['id'], safe='')}",
        owner_user_id=row.get("owner_user_id"),
        metadata={"chat_id": row["id"], "model": row.get("model"), "updated_at": row.get("updated_at")},
    )


def _resolve_message(message_id: str, prefix: str | None) -> dict[str, Any] | None:
    row = db.one(
        "SELECT m.id, m.chat_id, m.role, m.content, m.created_at, c.title, c.owner_user_id "
        "FROM messages m JOIN chats c ON c.id = m.chat_id WHERE m.id = ?",
        (message_id,),
    )
    if not row or not _can_access_owner(row.get("owner_user_id")):
        return None
    excerpt = " ".join((row.get("content") or "").split())[:120]
    subtitle = f"{row['role']} message in {row.get('title') or 'Untitled chat'}"
    if excerpt:
        subtitle = f"{subtitle} · {excerpt}"
    return _hit(
        kind="message",
        prefix=prefix,
        entity_id=row["id"],
        title=row.get("title") or "Untitled chat",
        subtitle=subtitle,
        route=f"/chats/{quote(row['chat_id'], safe='')}#message-{quote(row['id'], safe='')}",
        owner_user_id=row.get("owner_user_id"),
        metadata={"chat_id": row["chat_id"], "message_id": row["id"], "role": row["role"]},
    )


def _resolve_turn(turn_id: str, prefix: str | None) -> dict[str, Any] | None:
    row = db.one(
        "SELECT t.id, t.chat_id, t.user_id, t.state, t.status, c.title, c.owner_user_id "
        "FROM chat_turns t JOIN chats c ON c.id = t.chat_id WHERE t.id = ?",
        (turn_id,),
    )
    if not row:
        return _resolve_message(turn_id, prefix)
    if not _can_access_owner(row.get("owner_user_id")):
        return None
    parts = [f"Turn ({row['state']})", row.get("status") or "", row["chat_id"]]
    return _hit(
        kind="turn",
        prefix=prefix,
        entity_id=row["id"],
        title=row.get("title") or "Untitled chat",
        subtitle=" · ".join(part for part in parts if part),
        route=f"/chats/{quote(row['chat_id'], safe='')}#message-{quote(row['user_id'], safe='')}",
        owner_user_id=row.get("owner_user_id"),
        metadata={"chat_id": row["chat_id"], "turn_id": row["id"], "state": row["state"]},
    )


def _resolve_image(image_id: str, prefix: str | None) -> dict[str, Any] | None:
    row = db.one(
        "SELECT i.id, i.chat_id, i.message_id, i.name, i.mime_type, i.size, c.title, c.owner_user_id "
        "FROM chat_images i JOIN chats c ON c.id = i.chat_id WHERE i.id = ?",
        (image_id,),
    )
    if not row or not _can_access_owner(row.get("owner_user_id")):
        return None
    route = f"/chats/{quote(row['chat_id'], safe='')}"
    if row.get("message_id"):
        route += f"#message-{quote(row['message_id'], safe='')}"
    return _hit(
        kind="image",
        prefix=prefix,
        entity_id=row["id"],
        title=row.get("name") or row["id"],
        subtitle=f"{row['mime_type']} · in {row.get('title') or row['chat_id']}",
        route=route,
        owner_user_id=row.get("owner_user_id"),
        metadata={
            "chat_id": row["chat_id"],
            "message_id": row.get("message_id"),
            "mime_type": row["mime_type"],
        },
    )


def _resolve_output(output_id: str, prefix: str | None) -> dict[str, Any] | None:
    row = db.one(
        "SELECT o.id, o.chat_id, o.current_revision, c.title, c.owner_user_id "
        "FROM chat_outputs o JOIN chats c ON c.id = o.chat_id WHERE o.id = ?",
        (output_id,),
    )
    if not row or not _can_access_owner(row.get("owner_user_id")):
        return None
    return _hit(
        kind="output",
        prefix=prefix,
        entity_id=row["id"],
        title=f"Output in {row.get('title') or 'Untitled chat'}",
        subtitle=f"rev {row['current_revision']} · {row['chat_id']}",
        route=f"/chats/{quote(row['chat_id'], safe='')}",
        owner_user_id=row.get("owner_user_id"),
        metadata={"chat_id": row["chat_id"], "output_id": row["id"], "revision": row["current_revision"]},
    )


def _resolve_output_file(file_id: str, prefix: str | None) -> dict[str, Any] | None:
    row = db.one(
        "SELECT f.id, f.output_id, f.revision, f.name, f.mime_type, o.chat_id, c.title, c.owner_user_id "
        "FROM chat_output_files f JOIN chat_outputs o ON o.id = f.output_id "
        "JOIN chats c ON c.id = o.chat_id WHERE f.id = ?",
        (file_id,),
    )
    if not row or not _can_access_owner(row.get("owner_user_id")):
        return None
    return _hit(
        kind="output_file",
        prefix=prefix,
        entity_id=row["id"],
        title=row["name"],
        subtitle=f"{row['mime_type']} · {row['output_id']} rev {row['revision']}",
        route=f"/chats/{quote(row['chat_id'], safe='')}",
        owner_user_id=row.get("owner_user_id"),
        metadata={"chat_id": row["chat_id"], "output_id": row["output_id"], "revision": row["revision"]},
    )


def _resolve_run(query: str, prefix: str | None) -> dict[str, Any] | None:
    row = db.one(
        "SELECT id, workflow, workflow_id, status, trigger, owner_user_id, created_at "
        "FROM runs WHERE workflow_id = ? OR id = ?",
        (query, query),
    )
    if not row:
        return None
    if not _can_access_owner(row.get("owner_user_id")) and not access.allowed("workflow", row["workflow"]):
        return None
    wf = row["workflow"]
    wf_id = row["workflow_id"]
    route = (
        f"/workflows/{quote(wf, safe='')}/runs/{quote(wf_id, safe='')}"
        if wf
        else f"/runs/{quote(wf_id, safe='')}"
    )
    return _hit(
        kind="run",
        prefix=prefix,
        entity_id=wf_id,
        title=wf or wf_id,
        subtitle=" · ".join(
            part for part in (row["status"].replace("_", " "), row["trigger"], wf_id) if part
        ),
        route=route,
        owner_user_id=row.get("owner_user_id"),
        metadata={"workflow": wf, "workflow_id": wf_id, "run_row_id": row["id"], "status": row["status"]},
    )


def _resolve_workflow(workflow_id: str, prefix: str | None) -> dict[str, Any] | None:
    row = auth_store().one(
        "SELECT name, id FROM api_resource_ids WHERE kind = 'workflow' AND id = ?",
        (workflow_id,),
    )
    if not row or not access.allowed("workflow", row["name"]):
        return None
    name = row["name"]
    return _hit(
        kind="workflow",
        prefix=prefix,
        entity_id=row["id"],
        title=name,
        subtitle=f"Workflow · {row['id']}",
        route=f"/workflows/{quote(name, safe='')}",
        metadata={"workflow": name, "workflow_identity": row["id"]},
    )


def _resolve_schedule(schedule_id: str, prefix: str | None) -> dict[str, Any] | None:
    name = schedule_workflow_name(schedule_id)
    if not name or not access.allowed("workflow", name):
        return None
    return _hit(
        kind="schedule",
        prefix=prefix,
        entity_id=schedule_id,
        title=f"Schedule for {name}",
        subtitle=schedule_id,
        route=f"/workflows/{quote(name, safe='')}",
        metadata={"workflow": name, "schedule_id": schedule_id},
    )


def _resolve_agent(agent_id: str, prefix: str | None) -> dict[str, Any] | None:
    row = db.one("SELECT id, name, description FROM agent_profiles WHERE id = ?", (agent_id,))
    if not row or not access.allowed("agent", row["id"]):
        return None
    return _hit(
        kind="agent",
        prefix=prefix,
        entity_id=row["id"],
        title=row["name"],
        subtitle=row.get("description") or f"Agent · {row['id']}",
        route="/settings/agents",
        metadata={"agent_id": row["id"], "name": row["name"]},
    )


def _resolve_agent_call(call_id: str, prefix: str | None) -> dict[str, Any] | None:
    row = db.one(
        "SELECT a.id, a.parent_chat_id, a.child_chat_id, a.child_turn_id, a.target_agent_id, a.error, "
        "c.owner_user_id FROM agent_calls a JOIN chats c ON c.id = a.parent_chat_id WHERE a.id = ?",
        (call_id,),
    )
    if not row or not _can_access_owner(row.get("owner_user_id")):
        return None
    target_chat = row.get("child_chat_id") or row["parent_chat_id"]
    return _hit(
        kind="agent_call",
        prefix=prefix,
        entity_id=row["id"],
        title=f"Subagent call to {row['target_agent_id']}",
        subtitle=f"parent {row['parent_chat_id']} · child {target_chat}",
        route=f"/chats/{quote(target_chat, safe='')}",
        owner_user_id=row.get("owner_user_id"),
        metadata={
            "parent_chat_id": row["parent_chat_id"],
            "child_chat_id": row.get("child_chat_id"),
            "child_turn_id": row["child_turn_id"],
            "target_agent_id": row["target_agent_id"],
        },
    )


def _resolve_project(project_id: str, prefix: str | None) -> dict[str, Any] | None:
    row = db.one("SELECT id, full_name, default_branch, status FROM projects WHERE id = ?", (project_id,))
    if not row or not access.allowed("project", row["id"]):
        return None
    return _hit(
        kind="project",
        prefix=prefix,
        entity_id=row["id"],
        title=row["full_name"],
        subtitle=f"{row['status']} · {row['default_branch']} · {row['id']}",
        route="/settings/projects",
        metadata={"project_id": row["id"], "full_name": row["full_name"], "status": row["status"]},
    )


def _resolve_api_key(key_id: str, prefix: str | None) -> dict[str, Any] | None:
    row = auth_store().one(
        "SELECT id, owner_user_id, name, prefix, kind, revoked_at FROM api_keys WHERE id = ?",
        (key_id,),
    )
    if not row or not _can_access_owner(row.get("owner_user_id")):
        return None
    state = "revoked" if row.get("revoked_at") else "active"
    return _hit(
        kind="api_key",
        prefix=prefix,
        entity_id=row["id"],
        title=row["name"],
        subtitle=f"{row['kind']} · {state} · {row['prefix']}…",
        route="/settings/api-keys",
        owner_user_id=row.get("owner_user_id"),
        metadata={"kind": row["kind"], "revoked": bool(row.get("revoked_at"))},
    )


def _resolve_user(user_id: str, prefix: str | None) -> dict[str, Any] | None:
    who = access.principal()
    if who is not None and who.role != "admin" and who.user_id != user_id:
        return None
    row = auth_store().one(
        "SELECT id, username, display_name, role, status FROM auth_users WHERE id = ?",
        (user_id,),
    )
    if not row:
        return None
    return _hit(
        kind="user",
        prefix=prefix,
        entity_id=row["id"],
        title=row["display_name"] or row["username"],
        subtitle=f"@{row['username']} · {row['role']} · {row['status']}",
        route="/settings/users" if _is_admin() else "/settings/account",
        owner_user_id=row["id"],
        metadata={"username": row["username"], "role": row["role"], "status": row["status"]},
    )


def _resolve_session(session_id: str, prefix: str | None) -> dict[str, Any] | None:
    row = auth_store().one(
        "SELECT id, user_id, device, revoked_at, last_seen_at FROM auth_sessions WHERE id = ?",
        (session_id,),
    )
    if not row or not _can_access_owner(row.get("user_id")):
        return None
    state = "revoked" if row.get("revoked_at") else "active"
    return _hit(
        kind="session",
        prefix=prefix,
        entity_id=row["id"],
        title=f"Session ({state})",
        subtitle=f"{row.get('device') or 'Unknown device'} · {row['user_id']}",
        route="/settings/account",
        owner_user_id=row["user_id"],
        metadata={"user_id": row["user_id"], "revoked": bool(row.get("revoked_at"))},
    )


def _resolve_package(package_id: str, prefix: str | None) -> dict[str, Any] | None:
    if not _is_admin():
        return None
    row = db.one("SELECT id, source, status FROM pi_package_installations WHERE id = ?", (package_id,))
    if not row:
        return None
    return _hit(
        kind="package",
        prefix=prefix,
        entity_id=row["id"],
        title=row["source"],
        subtitle=f"Pi package · {row['status']} · {row['id']}",
        route="/settings/packages",
        metadata={"source": row["source"], "status": row["status"]},
    )


def _resolve_package_revision(revision_id: str, prefix: str | None) -> dict[str, Any] | None:
    if not _is_admin():
        return None
    row = db.one(
        "SELECT r.id, r.installation_id, p.source FROM pi_package_revisions r "
        "JOIN pi_package_installations p ON p.id = r.installation_id WHERE r.id = ?",
        (revision_id,),
    )
    if not row:
        return None
    return _hit(
        kind="package_revision",
        prefix=prefix,
        entity_id=row["id"],
        title=row["source"],
        subtitle=f"Package revision · {row['installation_id']}",
        route="/settings/packages",
        metadata={"installation_id": row["installation_id"], "source": row["source"]},
    )


def _resolve_app_instance(instance_id: str, prefix: str | None) -> dict[str, Any] | None:
    row = db.one(
        "SELECT id, owner_user_id, run_id, app_id, app_revision FROM app_instances WHERE id = ?",
        (instance_id,),
    )
    if row and _can_access_owner(row.get("owner_user_id")):
        run = db.one("SELECT workflow, workflow_id FROM runs WHERE id = ?", (row["run_id"],))
        route = (
            f"/workflows/{quote(run['workflow'], safe='')}/runs/{quote(run['workflow_id'], safe='')}"
            if run
            else "/settings/apps"
        )
        return _hit(
            kind="app_instance",
            prefix=prefix,
            entity_id=row["id"],
            title=f"App {row['app_id']} (rev {row['app_revision']})",
            subtitle=f"Workflow run app · {row['id']}",
            route=route,
            owner_user_id=row.get("owner_user_id"),
            metadata={"app_id": row["app_id"], "run_id": row["run_id"]},
        )
    mcp_row = db.one(
        "SELECT id, chat_id, turn_id, owner_user_id, title FROM mcp_app_instances WHERE id = ?",
        (instance_id,),
    )
    if mcp_row and _can_access_owner(mcp_row.get("owner_user_id")):
        return _hit(
            kind="app_instance",
            prefix=prefix,
            entity_id=mcp_row["id"],
            title=mcp_row.get("title") or "MCP App snapshot",
            subtitle=f"Chat app · {mcp_row['chat_id']}",
            route=f"/chats/{quote(mcp_row['chat_id'], safe='')}",
            owner_user_id=mcp_row.get("owner_user_id"),
            metadata={"chat_id": mcp_row["chat_id"], "turn_id": mcp_row["turn_id"]},
        )
    return None


def _resolve_audit(audit_id: str, prefix: str | None) -> dict[str, Any] | None:
    if not _is_admin():
        return None
    row = auth_store().one(
        "SELECT id, actor_user_id, subject_user_id, action, detail, created_at "
        "FROM auth_audit_events WHERE id = ?",
        (audit_id,),
    )
    if not row:
        return None
    return _hit(
        kind="audit_event",
        prefix=prefix,
        entity_id=row["id"],
        title=row["action"],
        subtitle=(
            f"actor {row.get('actor_user_id') or 'system'}"
            f" · subject {row.get('subject_user_id') or '—'}"
        ),
        route="/settings/users",
        owner_user_id=row.get("subject_user_id") or row.get("actor_user_id"),
        metadata={"action": row["action"], "actor_user_id": row.get("actor_user_id")},
    )


def _resolve_mcp_wait(wait_id: str, prefix: str | None) -> dict[str, Any] | None:
    row = db.one(
        "SELECT w.id, w.turn_id, w.tool, w.server, w.state, t.chat_id, c.owner_user_id "
        "FROM mcp_oauth_waits w JOIN chat_turns t ON t.id = w.turn_id "
        "JOIN chats c ON c.id = t.chat_id WHERE w.id = ?",
        (wait_id,),
    )
    if not row or not _can_access_owner(row.get("owner_user_id")):
        return None
    return _hit(
        kind="mcp_auth_wait",
        prefix=prefix,
        entity_id=row["id"],
        title=f"MCP auth wait · {row['server']}",
        subtitle=f"{row['tool']} ({row['state']}) · {row['chat_id']}",
        route=f"/chats/{quote(row['chat_id'], safe='')}",
        owner_user_id=row.get("owner_user_id"),
        metadata={"chat_id": row["chat_id"], "turn_id": row["turn_id"], "server": row["server"]},
    )


_DISPATCH = {
    "ch": _resolve_chat,
    "msg": _resolve_message,
    "trn": _resolve_turn,
    "img": _resolve_image,
    "out": _resolve_output,
    "ouf": _resolve_output_file,
    "wfr": _resolve_run,
    "wf": _resolve_workflow,
    "sch": _resolve_schedule,
    "agt": _resolve_agent,
    "call": _resolve_agent_call,
    "prj": _resolve_project,
    "key": _resolve_api_key,
    "usr": _resolve_user,
    "ses": _resolve_session,
    "pkg": _resolve_package,
    "pkgr": _resolve_package_revision,
    "app": _resolve_app_instance,
    "aud": _resolve_audit,
    "mwait": _resolve_mcp_wait,
}


def resolve(query: str) -> dict[str, Any]:
    """Resolve a prefixed (or legacy exact) ID to its matching entity, if authorized."""
    value = query.strip()
    if not value:
        return {"query": value, "recognized_prefix": None, "recognized_kind": None, "match": None}

    prefix = parse_prefix(value)
    if prefix is not None:
        resolver = _DISPATCH.get(prefix)
        match = resolver(value, prefix) if resolver else None
        return {
            "query": value,
            "recognized_prefix": prefix,
            "recognized_kind": PREFIX_KINDS.get(prefix),
            "match": match,
        }

    # Backwards-compatible exact lookup for legacy unprefixed IDs.
    if _LEGACY_RUN_RE.fullmatch(value):
        return {
            "query": value,
            "recognized_prefix": None,
            "recognized_kind": "run",
            "match": _resolve_run(value, None),
        }
    if _LEGACY_HEX_RE.fullmatch(value):
        for fn in (
            _resolve_chat,
            _resolve_run,
            _resolve_agent,
            _resolve_project,
            _resolve_turn,
            _resolve_message,
            _resolve_output,
            _resolve_workflow,
            _resolve_api_key,
            _resolve_user,
        ):
            match = fn(value, None)
            if match is not None:
                return {
                    "query": value,
                    "recognized_prefix": None,
                    "recognized_kind": match["kind"],
                    "match": match,
                }

    return {"query": value, "recognized_prefix": None, "recognized_kind": None, "match": None}
