"""Manage the signed-in account's CLI access and connection history."""

from __future__ import annotations

import time
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from .. import cli_preferences, cli_sessions
from ..auth_store import audit
from ..config import settings
from ..db import db
from ..security import Principal, require_user

router = APIRouter(prefix="/api/settings/cli", tags=["CLI settings"])
User = Annotated[Principal, Depends(require_user)]


class AgentOption(BaseModel):
    id: str
    name: str


class Device(BaseModel):
    id: str
    name: str
    status: Literal["Online", "Offline", "Not connected yet", "Expired", "Revoked"]
    created_at: float
    last_seen_at: float | None
    expires_at: float | None


class CliSettings(BaseModel):
    preferences: cli_preferences.Preferences
    agents: list[AgentOption]
    devices: list[Device]
    origin: str


@router.get("")
def get(who: User) -> CliSettings:
    preferences = cli_preferences.get(who.user_id)
    now = time.time()
    rows = db.query(
        """
        WITH keys AS (
            SELECT k.id, k.name, k.created_at, k.expires_at, k.revoked_at
            FROM api_keys k WHERE k.owner_user_id=? AND EXISTS (
                SELECT 1 FROM json_each(k.grants) AS g WHERE g.value ->> 'scope'='cli:connect'
            )
        ), presence AS (
            SELECT r.device_id, MAX(COALESCE(r.last_seen_at, c.created_at)) AS seen,
                MAX(r.connected_until) AS until
            FROM keys k JOIN cli_chats r ON r.device_id=k.id JOIN chats c ON c.id=r.chat_id
            WHERE c.owner_user_id=? GROUP BY r.device_id
        )
        SELECT k.id, COALESCE(l.name, (
                SELECT r.device_name FROM cli_chats r JOIN chats c ON c.id=r.chat_id
                WHERE r.device_id=k.id AND c.owner_user_id=? AND r.device_name IS NOT NULL
                ORDER BY COALESCE(r.last_seen_at,c.created_at) DESC, r.chat_id LIMIT 1
            ), k.name) AS name,k.created_at,k.expires_at,
            MAX(COALESCE(l.last_seen_at,0),COALESCE(p.seen,0)) AS last_seen,
            CASE WHEN k.revoked_at IS NOT NULL THEN 'Revoked'
                 WHEN k.expires_at<=? THEN 'Expired'
                 WHEN ? AND MAX(COALESCE(l.connected_until,0),COALESCE(p.until,0))>? THEN 'Online'
                 WHEN l.last_seen_at IS NULL AND p.seen IS NULL THEN 'Not connected yet'
                 ELSE 'Offline' END AS status
        FROM keys k LEFT JOIN cli_listeners l ON l.device_id=k.id
        LEFT JOIN presence p ON p.device_id=k.id
        ORDER BY (status='Online') DESC,last_seen DESC,k.created_at DESC,k.id
        """,
        (who.user_id, who.user_id, who.user_id, now, preferences.enabled, now),
    )
    return CliSettings(
        preferences=preferences,
        agents=[AgentOption(id=a["id"], name=a["name"]) for a in cli_sessions.profiles(who)],
        devices=[Device.model_validate({**row, "last_seen_at": row["last_seen"] or None}) for row in rows],
        origin=settings.public_url,
    )


@router.put("")
def update(who: User, body: cli_preferences.PreferencesUpdate) -> cli_preferences.Preferences:
    agent = body.default_agent_id
    if (
        agent is not None
        and agent != cli_preferences.get(who.user_id).default_agent_id
        and not any(a["id"] == agent for a in cli_sessions.profiles(who))
    ):
        raise HTTPException(422, "Choose an agent available to your account.")
    with db.transaction() as conn:
        changed_access = cli_preferences.enabled(who.user_id, conn) != body.enabled
        conn.execute(
            "INSERT INTO cli_preferences(user_id,enabled,default_agent_id,browser_prompts,"
            "share_tool_details) "
            "VALUES(?,?,?,?,?) ON CONFLICT(user_id) DO UPDATE SET enabled=excluded.enabled, "
            "default_agent_id=excluded.default_agent_id,browser_prompts=excluded.browser_prompts, "
            "share_tool_details=excluded.share_tool_details",
            (who.user_id, body.enabled, agent, body.browser_prompts, body.share_tool_details),
        )
        if not body.enabled and changed_access:
            for sql in (
                "UPDATE cli_pairings SET state='denied' WHERE user_id=? AND state='approved'",
                "UPDATE cli_chats SET connected_until=0,browser_selection=NULL "
                "WHERE device_id IN (SELECT id FROM api_keys WHERE owner_user_id=?)",
                "UPDATE chat_turns SET stop_requested=1 WHERE state='running' AND chat_id IN "
                "(SELECT r.chat_id FROM cli_chats r JOIN api_keys k ON k.id=r.device_id "
                "WHERE k.owner_user_id=?)",
                "UPDATE cli_listeners SET connected_until=0 "
                "WHERE device_id IN (SELECT id FROM api_keys WHERE owner_user_id=?)",
                "UPDATE cli_launches SET state='failed' WHERE state IN ('queued','claimed') "
                "AND device_id IN (SELECT id FROM api_keys WHERE owner_user_id=?)",
            ):
                conn.execute(sql, (who.user_id,))
        if changed_access:
            audit(conn, "cli.enabled" if body.enabled else "cli.disabled", who.user_id, who.user_id)
    return body
