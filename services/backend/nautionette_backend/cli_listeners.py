"""Account-scoped CLI presence and one-shot dispatch to opted-in listeners."""

from __future__ import annotations

import time
from typing import Literal
from uuid import UUID, uuid4

from fastapi import HTTPException
from pydantic import BaseModel, Field

from . import backup_runtime, cli_preferences, cli_sessions
from .background import is_draining
from .db import db
from .security import Principal

LAUNCH_SECONDS = 105
RECENT_SECONDS = 30 * 86400


class Target(BaseModel):
    id: str
    name: str
    connected: bool
    can_start: bool
    last_seen_at: float


class Targets(BaseModel):
    origin: str
    devices: list[Target]


class LaunchRequest(cli_sessions.Form):
    agent_id: str | None = Field(default=None, max_length=128)


class LaunchStatus(BaseModel):
    id: str
    state: Literal["queued", "claimed", "ready", "failed"]
    chat_id: str | None = None


class Work(BaseModel):
    id: str
    agent_id: str | None


class PollResult(BaseModel):
    work: Work | None


class Heartbeat(cli_sessions.Form):
    name: str = Field(min_length=1, max_length=100, pattern=r"\S")
    available: bool


class Completion(cli_sessions.Form):
    # The launch is also the native session UUID. The server verifies the
    # chat binding against it and the key, not just a client-provided chat ID.
    ready: bool


def targets(who: Principal, origin: str) -> Targets:
    if not cli_preferences.enabled(who.user_id):
        return Targets(origin=origin, devices=[])
    now = time.time()
    rows = db.query(
        """
        WITH presence AS (
            SELECT r.device_id, COALESCE(r.device_name,k.name) AS name,
                COALESCE(r.last_seen_at, NULLIF(r.connected_until,0), c.created_at) AS seen,
                r.connected_until, 0 AS can_start, 0 AS listener
            FROM api_keys k JOIN cli_chats r ON r.device_id=k.id JOIN chats c ON c.id=r.chat_id
            WHERE k.owner_user_id=? AND c.owner_user_id=k.owner_user_id
            UNION ALL
            SELECT r.device_id, r.name, r.last_seen_at, r.connected_until,
                (r.available AND r.connected_until>?), 1
            FROM api_keys k JOIN cli_listeners r ON r.device_id=k.id WHERE k.owner_user_id=?
        ), ranked AS (
            SELECT p.*, k.revoked_at IS NULL AND (k.expires_at IS NULL OR k.expires_at>?) AS live,
                MAX(seen) OVER device AS last_seen,
                MAX(connected_until) OVER device AS until,
                MAX(can_start) OVER device AS launchable,
                ROW_NUMBER() OVER (PARTITION BY device_id
                    ORDER BY (listener AND connected_until>?) DESC, seen DESC) AS rank
            FROM presence p JOIN api_keys k ON k.id=p.device_id
            WINDOW device AS (PARTITION BY p.device_id)
        )
        SELECT device_id AS id, name, live AND until>? AS connected, live AND launchable AS can_start,
            last_seen AS last_seen_at
        FROM ranked WHERE rank=1 AND last_seen>?
        ORDER BY can_start DESC, connected DESC, last_seen DESC LIMIT 30
        """,
        (who.user_id, now, who.user_id, now, now, now, now - RECENT_SECONDS),
    )
    return Targets(origin=origin, devices=[Target.model_validate(row) for row in rows])


def request_launch(who: Principal, device_id: str, body: LaunchRequest) -> LaunchStatus:
    backup_runtime.require_open()
    if is_draining():
        raise HTTPException(503, "Denkzeug is restarting; try again shortly")
    # Do not expose system agents through the new-chat path.
    if body.agent_id is not None or who.role != "admin":
        if not any(a["id"] == body.agent_id for a in cli_sessions.profiles(who)):
            raise HTTPException(403, "Choose an agent available to your account")
    now = time.time()
    launch_id = uuid4().hex
    with db.transaction() as conn:
        cli_preferences.require_enabled(who.user_id, conn)
        conn.execute("DELETE FROM cli_launches WHERE expires_at<=?", (now,))
        listener = conn.execute(
            "SELECT r.* FROM cli_listeners r JOIN api_keys k ON k.id=r.device_id "
            "WHERE k.id=? AND k.owner_user_id=? AND k.revoked_at IS NULL "
            "AND (k.expires_at IS NULL OR k.expires_at>?)",
            (device_id, who.user_id, now),
        ).fetchone()
        if not listener:
            raise HTTPException(404, "CLI listener not found")
        if not listener["available"] or listener["connected_until"] <= now:
            raise HTTPException(409, "This CLI cannot start a new chat right now")
        if conn.execute(
            "SELECT 1 FROM cli_launches WHERE device_id=? AND listener_id=? "
            "AND state IN ('queued','claimed')",
            (device_id, listener["runner_id"]),
        ).fetchone():
            raise HTTPException(409, "This CLI is already starting a chat; try again shortly")
        conn.execute(
            "INSERT INTO cli_launches(id,device_id,listener_id,agent_id,expires_at) VALUES(?,?,?,?,?)",
            (launch_id, device_id, listener["runner_id"], body.agent_id, now + LAUNCH_SECONDS),
        )
    return LaunchStatus(id=launch_id, state="queued")


def launch_status(who: Principal, launch_id: str) -> LaunchStatus:
    row = db.one(
        "SELECT q.id,q.state,q.chat_id,k.revoked_at,k.expires_at AS key_expires,q.expires_at,"
        "r.runner_id,r.connected_until,q.listener_id "
        "FROM cli_launches q JOIN api_keys k ON k.id=q.device_id "
        "LEFT JOIN cli_listeners r ON r.device_id=k.id "
        "WHERE q.id=? AND k.owner_user_id=?",
        (launch_id, who.user_id),
    )
    if not row:
        raise HTTPException(404, "CLI session request not found")
    now = time.time()
    if (
        not cli_preferences.enabled(who.user_id)
        or row["state"] == "failed"
        or row["revoked_at"] is not None
        or (row["key_expires"] is not None and row["key_expires"] <= now)
    ):
        return LaunchStatus(id=launch_id, state="failed")
    if row["state"] == "ready" and row["chat_id"]:
        return LaunchStatus(id=launch_id, state="ready", chat_id=row["chat_id"])
    if (
        row["state"] == "ready"
        or row["expires_at"] <= now
        or row["runner_id"] != row["listener_id"]
        or row["connected_until"] <= now
    ):
        return LaunchStatus(id=launch_id, state="failed")
    return LaunchStatus(id=launch_id, state=row["state"])


def poll(who: Principal, runner: UUID, body: Heartbeat) -> Work | None:
    device_id, listener_id = who.token_id, str(runner)
    now = time.time()
    with db.transaction() as conn:
        cli_preferences.require_enabled(who.user_id, conn)
        changed = conn.execute(
            "INSERT INTO cli_listeners(device_id,runner_id,name,last_seen_at,connected_until,available) "
            "VALUES(?,?,?,?,?,?) ON CONFLICT(device_id) DO UPDATE SET runner_id=excluded.runner_id, "
            "name=excluded.name,last_seen_at=excluded.last_seen_at,connected_until=excluded.connected_until, "
            "available=excluded.available WHERE cli_listeners.runner_id=excluded.runner_id "
            "OR cli_listeners.connected_until<=?",
            (
                device_id,
                listener_id,
                body.name.strip(),
                now,
                now + cli_sessions.LEASE_SECONDS,
                body.available,
                now,
            ),
        ).rowcount
        if not changed:
            raise HTTPException(409, "Another listener is already running with this device key")
        if not body.available or is_draining() or backup_runtime.blocked():
            return None
        row = conn.execute(
            "UPDATE cli_launches SET state='claimed' WHERE id=(SELECT id FROM cli_launches "
            "WHERE device_id=? AND listener_id=? AND state IN ('queued','claimed') AND expires_at>? "
            "ORDER BY expires_at LIMIT 1) "
            "RETURNING id,agent_id",
            (device_id, listener_id, now),
        ).fetchone()
    return Work.model_validate(dict(row)) if row else None


def complete(who: Principal, runner: UUID, launch_id: UUID, body: Completion) -> None:
    now = time.time()
    state = "ready" if body.ready else "failed"
    with db.transaction() as conn:
        chat = None
        if body.ready:
            chat = conn.execute(
                "SELECT r.chat_id FROM cli_chats r JOIN chats c ON c.id=r.chat_id "
                "WHERE r.device_id=? AND r.session_id=? AND c.owner_user_id=? "
                "AND r.connected_until>? AND r.browser_enabled",
                (who.token_id, str(launch_id), who.user_id, now),
            ).fetchone()
            if chat is None:
                raise HTTPException(409, "The new CLI chat is not connected")
        updated = conn.execute(
            "UPDATE cli_launches SET state=?,chat_id=? WHERE id=? AND device_id=? AND listener_id=? "
            "AND expires_at>? AND state IN ('claimed',?) AND EXISTS "
            "(SELECT 1 FROM cli_listeners r WHERE r.device_id=cli_launches.device_id "
            "AND r.runner_id=cli_launches.listener_id AND r.connected_until>?)",
            (
                state,
                chat["chat_id"] if chat else None,
                launch_id.hex,
                who.token_id,
                str(runner),
                now,
                state,
                now,
            ),
        ).rowcount
        if not updated:
            raise HTTPException(409, "The CLI session request is no longer active")


def disconnect(who: Principal, runner: UUID) -> None:
    db.execute(
        "UPDATE cli_listeners SET last_seen_at=?,connected_until=0,available=0 "
        "WHERE device_id=? AND runner_id=?",
        (time.time(), who.token_id, str(runner)),
    )
