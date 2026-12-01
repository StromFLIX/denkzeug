from __future__ import annotations

import hashlib
import hmac
import ipaddress
import json
import os
import re
import secrets
import time
from typing import Any
from urllib.parse import urlencode, urlsplit

from fastapi import HTTPException
from nautionette.brand import NAME

from . import projects
from .db import db
from .events import bus

BASE_PATH = "/api/projects/github-app"
COOKIE = "__Host-nautionette-github-setup"
REGISTERED_SETTING = "github_projects_registered_app"
SETUP_SECONDS = 3600
MAX_WEBHOOK_BYTES = 2 * 1024 * 1024


def digest(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def public_origin(value: str) -> str:
    try:
        parsed = urlsplit(value.strip())
        host = parsed.hostname or ""
        valid = (
            parsed.scheme == "https"
            and host
            and not parsed.username
            and not parsed.password
            and parsed.path in {"", "/"}
            and not parsed.query
            and not parsed.fragment
            and re.fullmatch(r"[A-Za-z0-9.-]+", host)
            and "." in host
            and not host.endswith((".localhost", ".local", ".internal", "."))
        )
        try:
            valid = valid and ipaddress.ip_address(host).is_global
        except ValueError:
            pass
        if not valid or (parsed.port is not None and parsed.port != 443):
            raise ValueError
    except ValueError as exc:
        raise HTTPException(
            422, "GitHub needs a public HTTPS instance URL, such as https://denkzeug.example.com"
        ) from exc
    return f"https://{host}"


def registered_app() -> dict[str, Any]:
    return db.get_setting(REGISTERED_SETTING, {})


def status() -> dict[str, Any]:
    registered = registered_app()
    connections = [projects.app_status(config["id"]) for config in projects.app_configs()]
    return {
        "connections": connections,
        "configured": any(connection["configured"] for connection in connections),
        "registered": bool(registered),
        "public_url": registered.get("public_url")
        or os.environ.get("GITHUB_APP_PUBLIC_URL", "")
        or next((connection["public_url"] for connection in connections if connection["public_url"]), ""),
    }


async def migrate_public_url(connection_id: str, public_url: str, callbacks_updated: bool) -> dict[str, Any]:
    """Move local App metadata only after its owner updates GitHub registration.

    Callback URLs cannot be edited/read through the GitHub App API. Require an
    explicit owner attestation AND independently verify the webhook destination.
    Never rewrite credentials or in-progress browser-bound setup state.
    """
    origin = public_origin(public_url)
    if not callbacks_updated:
        raise HTTPException(
            409, "Update GitHub callback/setup/webhook URLs first, then confirm callbacks_updated"
        )
    configured = os.environ.get("GITHUB_APP_PUBLIC_URL", "")
    if configured and public_origin(configured) != origin:
        raise HTTPException(
            409, "Update GITHUB_APP_PUBLIC_URL and redeploy before migrating the saved App origin"
        )
    config = projects.app_config(connection_id)
    hook = await projects.github("GET", "/app/hook/config", projects.app_jwt(config))
    if hook.get("url") != origin + BASE_PATH + "/webhook":
        raise HTTPException(
            409, "GitHub webhook URL does not match the requested instance; keep the old origin"
        )
    app_id = str(config["app_id"])
    changed = []
    with db.transaction() as connection:
        selected = connection.execute(
            "SELECT config FROM github_project_connections WHERE id = ?", (connection_id,)
        ).fetchone()
        if not selected or json.loads(selected["config"]).get("app_id") != config["app_id"]:
            raise HTTPException(
                409, "GitHub connection changed during verification; re-read it before retrying"
            )
        if connection.execute(
            "SELECT 1 FROM github_app_setups WHERE expires_at >= ? LIMIT 1", (time.time(),)
        ).fetchone():
            raise HTTPException(
                409, "Finish pending GitHub setup attempts or let them expire before migrating"
            )
        for row in connection.execute("SELECT id, config FROM github_project_connections").fetchall():
            current = json.loads(row["config"])
            if str(current.get("app_id")) == app_id:
                current["public_url"] = origin
                connection.execute(
                    "UPDATE github_project_connections SET config = ? WHERE id = ?",
                    (json.dumps(current), row["id"]),
                )
                changed.append(row["id"])
        registered = connection.execute(
            "SELECT value FROM settings WHERE key = ?", (REGISTERED_SETTING,)
        ).fetchone()
        if registered:
            current = json.loads(registered["value"])
            if str(current.get("app_id")) == app_id:
                current["public_url"] = origin
                connection.execute(
                    "UPDATE settings SET value = ? WHERE key = ?", (json.dumps(current), REGISTERED_SETTING)
                )
    for identifier in changed:
        projects.invalidate_tokens(identifier)
    bus.publish("projects.github_event", {"event": "public_url_changed", "connection_id": connection_id})
    return {"public_url": origin, "connection_ids": changed}


def begin(
    public_url: str, organization: str = "", connection_id: str = "", new_app: bool = False
) -> dict[str, str]:
    origin = public_origin(os.environ.get("GITHUB_APP_PUBLIC_URL") or public_url)
    organization = organization.strip()
    if organization and not re.fullmatch(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,37}[A-Za-z0-9])?", organization):
        raise HTTPException(422, "Enter a GitHub organization name, not a URL")
    config = projects.app_config(connection_id) if connection_id else ({} if new_app else registered_app())
    if config and not config.get("slug"):
        raise HTTPException(409, "This GitHub App has no installation URL; configure it again")
    if config.get("public_url") and config["public_url"] != origin:
        raise HTTPException(409, "Use the public URL where this App was registered to finish setup")
    # Reuse App credentials, not the previous installation's state or webhook history.
    config = {
        key: config[key]
        for key in ("app_id", "private_key", "webhook_secret", "slug", "public_url")
        if key in config
    }
    state = secrets.token_urlsafe(32)
    db.execute("DELETE FROM github_app_setups WHERE expires_at < ?", (time.time(),))
    db.execute(
        "INSERT INTO github_app_setups (state_hash, phase, expires_at, public_url, organization, config) "
        "VALUES (?, 'created', ?, ?, ?, ?)",
        (digest(state), time.time() + SETUP_SECONDS, origin, organization, json.dumps(config)),
    )
    return {"start_url": f"{origin}{BASE_PATH}/start?{urlencode({'state': state})}"}


def session(state: str, browser: str, phase: str) -> dict[str, Any]:
    row = db.one("SELECT * FROM github_app_setups WHERE state_hash = ?", (digest(state),))
    if (
        not row
        or row["expires_at"] < time.time()
        or row["phase"] != phase
        or (phase != "created" and not hmac.compare_digest(row["browser_hash"], digest(browser)))
    ):
        raise HTTPException(
            400, "GitHub setup expired or was already used. Return to Projects and connect again."
        )
    return row


def claim(row: dict[str, Any], phase: str) -> None:
    updated = db.execute(
        "UPDATE github_app_setups SET phase = ? WHERE state_hash = ? AND phase = ?",
        (phase, row["state_hash"], row["phase"]),
    ).rowcount
    if not updated:
        raise HTTPException(409, "GitHub setup is already being handled")


def installation_url(config: dict[str, Any], state: str) -> str:
    return f"https://github.com/apps/{config['slug']}/installations/new?{urlencode({'state': state})}"


def start(state: str) -> dict[str, Any]:
    row = session(state, "", "created")
    config = json.loads(row["config"])
    claim(row, "installation" if config else "manifest")
    browser = secrets.token_urlsafe(32)
    db.execute(
        "UPDATE github_app_setups SET browser_hash = ? WHERE state_hash = ?", (digest(browser), digest(state))
    )
    if config:
        return {"browser": browser, "url": installation_url(config, state)}
    origin = row["public_url"]
    owner = f"organizations/{row['organization']}/settings" if row["organization"] else "settings"
    return {
        "browser": browser,
        "url": f"https://github.com/{owner}/apps/new?{urlencode({'state': state})}",
        "manifest": {
            "name": f"{NAME}-{secrets.token_hex(4)}",
            "url": origin,
            "public": False,
            "description": f"GitHub repositories for {NAME} chat workspaces",
            "redirect_url": f"{origin}{BASE_PATH}/callback",
            "setup_url": f"{origin}{BASE_PATH}/installed",
            "setup_on_update": True,
            "request_oauth_on_install": False,
            "hook_attributes": {"url": f"{origin}{BASE_PATH}/webhook", "active": True},
            "default_permissions": {
                "contents": "write",
                "metadata": "read",
                "workflows": "write",
                "issues": "write",
            },
            "default_events": ["push", "repository", "issue_comment"],
        },
    }


async def convert(state: str, browser: str, code: str) -> str:
    row = session(state, browser, "manifest")
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,200}", code):
        raise HTTPException(400, "GitHub registration was cancelled or returned no code")
    claim(row, "converting")
    result = await projects.github("POST", f"/app-manifests/{code}/conversions", "")
    if not re.fullmatch(r"[A-Za-z0-9-]+", result.get("slug", "")):
        raise HTTPException(502, "GitHub returned an invalid App registration")
    config = {
        "app_id": str(result["id"]),
        "private_key": result["pem"],
        "webhook_secret": result["webhook_secret"],
        "slug": result["slug"],
        "public_url": row["public_url"],
        "installation_id": "",
    }
    projects.app_jwt(config)
    db.set_setting(REGISTERED_SETTING, config)
    db.execute(
        "UPDATE github_app_setups SET phase = 'installation', config = ? WHERE state_hash = ?",
        (json.dumps(config), digest(state)),
    )
    return installation_url(config, state)


async def installed(state: str, browser: str, installation_id: str, action: str = "") -> str:
    row = session(state, browser, "installation")
    origin = row["public_url"]
    if action == "request":
        claim(row, "requested")
        return f"{origin}/settings/projects?github=pending"
    if not re.fullmatch(r"[0-9]{1,30}", installation_id):
        raise HTTPException(400, "GitHub did not return an installation")
    claim(row, "verifying")
    config = json.loads(row["config"])
    try:
        installation = await projects.github(
            "GET",
            f"/app/installations/{installation_id}",
            projects.app_jwt(config),
        )
        if (
            str(installation.get("app_id")) != config["app_id"]
            or installation.get("suspended_at")
            or installation.get("permissions", {}).get("contents") != "write"
        ):
            raise HTTPException(
                422, "This installation must belong to the registered App and allow Contents: read and write"
            )
    except HTTPException:
        db.execute(
            "UPDATE github_app_setups SET phase = 'installation' WHERE state_hash = ?", (digest(state),)
        )
        raise
    config.update(
        installation_id=installation_id,
        installation_status="connected",
        account=installation.get("account", {}).get("login", ""),
        workflows=installation.get("permissions", {}).get("workflows") == "write",
    )
    existing = next(
        (
            item
            for item in projects.app_configs()
            if item["app_id"] == config["app_id"] and item["installation_id"] == installation_id
        ),
        {},
    )
    projects.save_connection(existing | config)
    if registered_app().get("app_id") == config["app_id"]:
        db.execute("DELETE FROM settings WHERE key = ?", (REGISTERED_SETTING,))
    db.execute("DELETE FROM github_app_setups WHERE state_hash = ?", (digest(state),))
    return f"{origin}/settings/projects?github=connected"


def webhook(body: bytes, signature: str, event: str, delivery: str) -> dict[str, Any]:
    if len(body) > MAX_WEBHOOK_BYTES:
        raise HTTPException(413, "GitHub webhook is too large")
    if not re.fullmatch(r"sha256=[a-f0-9]{64}", signature):
        raise HTTPException(401, "Invalid GitHub webhook signature")
    configs = [*projects.app_configs(), registered_app()]
    # Registrations may complete in either order; their signed pings remain valid.
    configs.extend(
        json.loads(row["config"])
        for row in db.query("SELECT config FROM github_app_setups WHERE expires_at >= ?", (time.time(),))
    )
    verified = [
        candidate
        for candidate in configs
        if candidate.get("webhook_secret")
        and hmac.compare_digest(
            signature,
            "sha256=" + hmac.new(candidate["webhook_secret"].encode(), body, hashlib.sha256).hexdigest(),
        )
    ]
    if not verified:
        raise HTTPException(401, "Invalid GitHub webhook signature")
    if not re.fullmatch(r"[A-Za-z0-9-]{1,128}", delivery):
        raise HTTPException(400, "Invalid GitHub webhook delivery")
    try:
        payload = json.loads(body)
        if not isinstance(payload, dict):
            raise ValueError
        installation = payload.get("installation") or {}
        repository = payload.get("repository") or {}
        if not isinstance(installation, dict) or not isinstance(repository, dict):
            raise ValueError
    except (ValueError, UnicodeError) as exc:
        raise HTTPException(400, "Invalid GitHub webhook payload") from exc
    if event not in {
        "ping",
        "installation",
        "installation_repositories",
        "repository",
        "push",
        "issue_comment",
    }:
        return {"ok": True, "ignored": True}
    # An App can have multiple installations sharing the same signing secret.
    config = next(
        (
            candidate
            for candidate in verified
            if candidate.get("id") and str(installation.get("id")) == candidate.get("installation_id")
        ),
        verified[0] if event == "ping" else None,
    )
    if not config:
        return {"ok": True, "ignored": True}
    if event == "issue_comment":
        from .github_mentions import accept

        result = accept(config, payload)
        record_webhook(config, event, payload, result)
        return result
    db.execute("DELETE FROM github_webhook_deliveries WHERE received_at < ?", (time.time() - 7 * 86400,))
    if not db.execute(
        "INSERT OR IGNORE INTO github_webhook_deliveries VALUES (?,?)",
        (f"{config['app_id']}:{delivery}", time.time()),
    ).rowcount:
        return {"ok": True, "duplicate": True}
    if event in {"installation", "installation_repositories", "repository"}:
        projects.invalidate_tokens(config["id"])
    if event == "installation":
        action = payload.get("action")
        if action in {"deleted", "suspend", "unsuspend", "new_permissions_accepted"}:
            config["installation_status"] = {"deleted": "removed", "suspend": "suspended"}.get(
                action, "connected"
            )
            permissions = installation.get("permissions") or {}
            config["workflows"] = permissions.get("workflows") == "write"
            if action in {"unsuspend", "new_permissions_accepted"} and permissions.get("contents") != "write":
                config["installation_status"] = "permissions_required"
    full_name = repository.get("full_name", "")
    if event in {"repository", "push"} and re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", full_name):
        db.execute(
            "UPDATE projects SET full_name = ?, default_branch = COALESCE(?, default_branch) "
            "WHERE repository_id = ? AND connection_id = ?",
            (full_name, repository.get("default_branch"), repository.get("id"), config["id"]),
        )
    record_webhook(config, event, payload)
    return {"ok": True}


def record_webhook(
    config: dict[str, Any], event: str, payload: dict[str, Any], result: dict[str, Any] | None = None
) -> None:
    """Record verified deliveries, including accepted and ignored issue comments."""
    if config.get("id"):
        config["webhook"] = {"last_received_at": time.time(), "event": event}
        db.execute(
            "UPDATE github_project_connections SET config = ? WHERE id = ?",
            (json.dumps(config), config["id"]),
        )
    bus.publish(
        "projects.github_event",
        {
            "event": event,
            "action": payload.get("action", ""),
            "repository_id": (payload.get("repository") or {}).get("id"),
            "connection_id": config.get("id", ""),
            **({"result": result} if result is not None else {}),
        },
    )
