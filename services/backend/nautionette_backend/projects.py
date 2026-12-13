from __future__ import annotations

import asyncio
import base64
import json
import os
import re
import shutil
import time
from pathlib import Path
from typing import Any, NotRequired, TypedDict

import httpx
import jwt
from fastapi import HTTPException
from nautionette.chat_sessions import worktree_lock
from nautionette.ids import is_chat_id, is_project_id, new_id

from .background import spawn
from .backup_write_fence import background_writer, finish_on_cancel
from .clients.http import shared
from .db import db

PROJECTS_DIR = Path(os.environ.get("PROJECTS_DIR", "/projects"))
_tokens: dict[tuple[str, int | None], tuple[str, float]] = {}


class GitHubAppStatus(TypedDict):
    id: str
    app_id: str
    installation_id: str
    slug: str
    configured: bool
    installation_status: str
    account: str
    automatic: bool
    public_url: str
    webhook: dict[str, Any]
    mention_user_ids: list[int]
    mention_acknowledge: bool
    mention_inbox: dict[str, Any] | None
    install_url: str


class GitHubRepositoryItem(TypedDict):
    id: int | None
    full_name: str | None
    private: bool | None
    default_branch: str | None


class GitHubRepositoriesPage(TypedDict):
    connection_id: str
    total_count: int
    repositories: list[GitHubRepositoryItem]


class AgentProjectCredential(TypedDict):
    full_name: str
    token: str
    expires_at: str


class PreparedWorktrees(TypedDict):
    project_baselines: NotRequired[dict[str, str]]
    project_remotes: NotRequired[dict[str, str]]


def app_configs() -> list[dict[str, Any]]:
    return [
        json.loads(row["config"]) | {"id": row["id"]}
        for row in db.query("SELECT * FROM github_project_connections ORDER BY id")
    ]


def app_config(connection_id: str = "") -> dict[str, Any]:
    if connection_id:
        row = db.one("SELECT * FROM github_project_connections WHERE id = ?", (connection_id,))
        if not row:
            raise HTTPException(404, "GitHub connection not found")
        return json.loads(row["config"]) | {"id": row["id"]}
    configs = app_configs()
    if len(configs) > 1:
        raise HTTPException(422, "Choose a GitHub connection")
    return configs[0] if configs else {}


def save_connection(config: dict[str, Any]) -> str:
    connection_id = f"{config['app_id']}-{config['installation_id']}"
    db.execute(
        "INSERT INTO github_project_connections (id, config) VALUES (?,?) "
        "ON CONFLICT(id) DO UPDATE SET config = excluded.config",
        (connection_id, json.dumps({key: value for key, value in config.items() if key != "id"})),
    )
    invalidate_tokens(connection_id)
    return connection_id


def invalidate_tokens(connection_id: str) -> None:
    for key in list(_tokens):
        if key[0] == connection_id:
            del _tokens[key]


def app_status(connection_id: str = "") -> GitHubAppStatus:
    config = app_config(connection_id)
    return {
        "id": str(config.get("id", "")),
        "app_id": str(config.get("app_id", "")),
        "installation_id": str(config.get("installation_id", "")),
        "slug": str(config.get("slug", "")),
        "configured": bool(config.get("private_key") and config.get("installation_id"))
        and config.get("installation_status", "connected") == "connected",
        "installation_status": str(config.get("installation_status", "")),
        "account": str(config.get("account", "")),
        "automatic": bool(config.get("webhook_secret")),
        "public_url": str(config.get("public_url", "")),
        "webhook": config.get("webhook", {}),
        "mention_user_ids": config.get("mention_user_ids", []),
        "mention_acknowledge": bool(config.get("mention_acknowledge", True)),
        "mention_inbox": db.one(
            "SELECT COUNT(*) AS pending, COALESCE(SUM(attempts > 0), 0) AS retrying "
            "FROM github_mentions WHERE connection_id = ? AND state IN ('pending', 'acknowledged')",
            (config.get("id", ""),),
        ),
        "install_url": f"https://github.com/apps/{config['slug']}/installations/new"
        if config.get("slug")
        else "",
    }


def app_jwt(config: dict[str, Any]) -> str:
    try:
        now = int(time.time())
        return jwt.encode(
            {"iat": now - 60, "exp": now + 540, "iss": config["app_id"]},
            config["private_key"],
            algorithm="RS256",
        )
    except (KeyError, ValueError, TypeError, jwt.PyJWTError) as exc:
        raise HTTPException(422, "A valid GitHub App ID and RSA private key are required") from exc


async def github(method: str, path: str, token: str, **kwargs) -> dict[str, Any]:
    try:
        response = await shared().request(
            method,
            "https://api.github.com" + path,
            headers={
                **({"Authorization": f"Bearer {token}"} if token else {}),
                "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": "2022-11-28",
            },
            timeout=30,
            **kwargs,
        )
    except httpx.HTTPError as exc:
        raise HTTPException(502, "GitHub is unreachable; try again") from exc
    if not response.is_success:
        raise HTTPException(
            502,
            f"GitHub returned {response.status_code}; check the App installation and repository permissions",
        )
    return response.json() if response.content else {}


async def configure(app_id: str, installation_id: str, private_key: str) -> GitHubAppStatus:
    existing = next(
        (
            config
            for config in app_configs()
            if config["app_id"] == app_id and config["installation_id"] == installation_id
        ),
        {},
    )
    config = existing | {
        "app_id": app_id,
        "installation_id": installation_id,
        "private_key": private_key.strip() or existing.get("private_key", ""),
    }
    token = app_jwt(config)
    app = await github("GET", "/app", token)
    installation = await github("GET", f"/app/installations/{installation_id}", token)
    if (
        str(installation.get("app_id")) != app_id
        or installation.get("suspended_at")
        or installation.get("permissions", {}).get("contents") != "write"
    ):
        raise HTTPException(
            422, "The GitHub App installation must be active and allow Contents: read and write"
        )
    config["slug"] = app["slug"]
    config["workflows"] = installation.get("permissions", {}).get("workflows") == "write"
    config["account"] = installation.get("account", {}).get("login", "")
    config["installation_status"] = "connected"
    return app_status(save_connection(config))


async def installation_token(repository_id: int | None = None, connection_id: str = "") -> str:
    config = app_config(connection_id)
    key = (config.get("id", ""), repository_id)
    cached = _tokens.get(key)
    if cached and cached[1] > time.time() and config.get("installation_status", "connected") == "connected":
        return cached[0]
    result = await installation_access(repository_id, config.get("id", ""))
    token = str(result["token"])
    _tokens[key] = (token, time.time() + 3000)
    return token


async def installation_access(repository_id: int | None = None, connection_id: str = "") -> dict[str, Any]:
    config = app_config(connection_id)
    if not config.get("installation_id") or config.get("installation_status", "connected") != "connected":
        raise HTTPException(409, "Connect a GitHub App in Projects settings first")
    permissions = {"contents": "write"}
    if config.get("workflows"):
        permissions["workflows"] = "write"
    payload: dict[str, Any] = {"permissions": permissions}
    if repository_id is not None:
        payload["repository_ids"] = [repository_id]
    return await github(
        "POST", f"/app/installations/{config['installation_id']}/access_tokens", app_jwt(config), json=payload
    )


async def repositories(page: int, connection_id: str = "") -> GitHubRepositoriesPage:
    config = app_config(connection_id)
    result = await github(
        "GET",
        f"/installation/repositories?per_page=50&page={page}",
        await installation_token(connection_id=config.get("id", "")),
    )
    return {
        "connection_id": config["id"],
        "total_count": result["total_count"],
        "repositories": [
            {
                "id": repository.get("id"),
                "full_name": repository.get("full_name"),
                "private": repository.get("private"),
                "default_branch": repository.get("default_branch"),
            }
            for repository in result["repositories"]
        ],
    }


def checkout(project_id: str) -> Path:
    if not is_project_id(project_id):
        raise HTTPException(422, "Invalid project ID")
    path = PROJECTS_DIR / project_id
    if path.is_symlink():
        raise HTTPException(409, "Project checkout cannot be a symlink")
    return path


def list_projects() -> list[dict[str, Any]]:
    return [
        row | {"path": f"/projects/{row['id']}"}
        for row in db.query("SELECT * FROM projects WHERE status != 'archived' ORDER BY full_name")
    ]


def selection(value: Any) -> list[str]:
    if not isinstance(value, list) or len(value) > 20 or any(not isinstance(item, str) for item in value):
        raise HTTPException(422, "project_ids must be a list of at most 20 project IDs")
    selected = [str(item) for item in dict.fromkeys(value)]
    for project_id in selected:
        project = db.one("SELECT status FROM projects WHERE id = ?", (project_id,))
        if not project or project["status"] != "ready" or not checkout(project_id).is_dir():
            raise HTTPException(422, "A selected project is no longer ready; update the project selection")
    return selected


async def add_repository(full_name: str, connection_id: str = "") -> dict[str, Any]:
    if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", full_name):
        raise HTTPException(422, "Repository must be owner/name")
    config = app_config(connection_id)
    repository = await github(
        "GET", f"/repos/{full_name}", await installation_token(connection_id=config.get("id", ""))
    )
    connection_id = str(config["id"])
    await installation_token(repository["id"], connection_id)
    existing = db.one("SELECT * FROM projects WHERE repository_id = ?", (repository["id"],))
    if existing:
        if existing["connection_id"] != connection_id:
            raise HTTPException(409, "This repository already belongs to another GitHub connection")
        # GitHub's numeric ID survives a rename. Refresh the canonical name even
        # if a rename webhook was missed, without replacing the saved checkout.
        db.execute(
            "UPDATE projects SET full_name = ?, default_branch = ? WHERE id = ?",
            (repository["full_name"], repository["default_branch"], existing["id"]),
        )
        existing = existing | {
            "full_name": repository["full_name"],
            "default_branch": repository["default_branch"],
        }
        if existing["status"] == "archived":
            if not checkout(existing["id"]).is_dir():
                raise HTTPException(409, "The saved checkout is missing")
            db.execute("UPDATE projects SET status = 'ready' WHERE id = ?", (existing["id"],))
        elif existing["status"] == "failed":
            db.execute("UPDATE projects SET status = 'cloning', error = '' WHERE id = ?", (existing["id"],))
            spawn(clone(existing), name=f"clone-{existing['id']}")
        return db.one("SELECT * FROM projects WHERE id = ?", (existing["id"],)) or existing
    project = {
        "id": new_id("prj"),
        "repository_id": repository["id"],
        "connection_id": connection_id,
        "full_name": repository["full_name"],
        "default_branch": repository["default_branch"],
        "status": "cloning",
        "error": "",
    }
    db.execute(
        "INSERT INTO projects (id, repository_id, full_name, default_branch, status, connection_id) "
        "VALUES (?,?,?,?,?,?)",
        (
            project["id"],
            project["repository_id"],
            project["full_name"],
            project["default_branch"],
            "cloning",
            connection_id,
        ),
    )
    spawn(clone(project), name=f"clone-{project['id']}")
    return project


async def git(*args: str, env: dict[str, str] | None = None) -> None:
    await finish_on_cancel(asyncio.create_task(_git(*args, env=env)))


async def _git(*args: str, env: dict[str, str] | None = None) -> None:
    process = await asyncio.create_subprocess_exec(
        "git",
        *args,
        env=env,
        stdout=asyncio.subprocess.DEVNULL,
        stderr=asyncio.subprocess.DEVNULL,
    )
    try:
        async with asyncio.timeout(600):
            code = await process.wait()
        if code:
            raise RuntimeError("Git operation failed; verify repository access and available disk space")
    finally:
        if process.returncode is None:
            process.kill()
            await process.wait()


@background_writer
async def clone(project: dict[str, Any]) -> None:
    destination = checkout(project["id"])
    staging = PROJECTS_DIR / (project["id"] + ".clone")
    try:
        PROJECTS_DIR.mkdir(parents=True, exist_ok=True)
        if destination.exists():
            raise RuntimeError("A checkout already exists; it has been left untouched")
        if staging.exists():
            shutil.rmtree(staging)
        token = await installation_token(project["repository_id"], project["connection_id"])
        credentials = base64.b64encode(f"x-access-token:{token}".encode()).decode()
        environment = dict(
            os.environ,
            GIT_TERMINAL_PROMPT="0",
            GIT_CONFIG_COUNT="1",
            GIT_CONFIG_KEY_0="http.https://github.com/.extraheader",
            GIT_CONFIG_VALUE_0=f"Authorization: Basic {credentials}",
        )
        await git(
            "clone", "--", f"https://github.com/{project['full_name']}.git", str(staging), env=environment
        )
        staging.rename(destination)
        db.execute("UPDATE projects SET status = 'ready', error = '' WHERE id = ?", (project["id"],))
    except asyncio.CancelledError:
        db.execute(
            "UPDATE projects SET status = 'failed', error = 'Download interrupted; retry' WHERE id = ?",
            (project["id"],),
        )
        raise
    except Exception:
        db.execute(
            "UPDATE projects SET status = 'failed', error = ? WHERE id = ?",
            ("Download failed; check GitHub App access and disk space, then retry", project["id"]),
        )
    finally:
        if staging.exists():
            shutil.rmtree(staging, ignore_errors=True)


def archive(project_id: str) -> None:
    project = db.one("SELECT * FROM projects WHERE id = ?", (project_id,))
    if not project:
        raise HTTPException(404, "Project not found")
    if project["status"] == "cloning" or db.one(
        "SELECT * FROM project_leases WHERE project_id = ?", (project_id,)
    ):
        raise HTTPException(409, "Project is in use; try again when it is idle")
    db.execute("UPDATE projects SET status = 'archived' WHERE id = ?", (project_id,))


async def agent_credentials(project_ids: list[str]) -> list[AgentProjectCredential]:
    selected = selection(project_ids)
    credentials: dict[int, AgentProjectCredential] = {}

    async def issue(index: int) -> None:
        project = db.one("SELECT * FROM projects WHERE id = ?", (selected[index],))
        if project is None:
            raise HTTPException(404, f"Project {selected[index]} not found")
        access = await installation_access(project["repository_id"], project["connection_id"])
        # Record each success before yielding so cancellation cannot lose it.
        credentials[index] = {
            "full_name": project["full_name"],
            "token": access["token"],
            "expires_at": access["expires_at"],
        }

    try:
        batch_size = 4
        for start in range(0, len(selected), batch_size):
            # Drain the batch before handling a failure: another request may
            # already have issued a token. Don't issue further batches on error.
            results = await asyncio.gather(
                *(issue(index) for index in range(start, min(start + batch_size, len(selected)))),
                return_exceptions=True,
            )
            for result in results:
                if isinstance(result, BaseException):
                    raise result
        return [credentials[index] for index in range(len(selected))]
    except BaseException:
        await revoke_credentials(list(credentials.values()))
        raise


async def revoke_credentials(credentials: list[AgentProjectCredential]) -> None:
    for credential in credentials:
        try:
            await github("DELETE", "/installation/token", credential["token"])
        except HTTPException:
            pass


def prepare_worktrees(chat_id: str, project_ids: list[str]) -> PreparedWorktrees:
    if not project_ids:
        return {}
    if not is_chat_id(chat_id):
        raise ValueError("Invalid chat ID")
    baselines: dict[str, str] = {}
    remotes: dict[str, str] = {}
    with worktree_lock(chat_id, wait_seconds=30):
        for project_id in selection(project_ids):
            directory = PROJECTS_DIR / ".sessions" / project_id / chat_id
            if any(parent.is_symlink() for parent in (directory, directory.parent, directory.parent.parent)):
                raise ValueError("Project worktrees cannot be symlinks")
            directory.mkdir(parents=True, exist_ok=True)
            touch_worktree(project_id, chat_id)
            project = db.one("SELECT default_branch, full_name FROM projects WHERE id = ?", (project_id,))
            if project is None:
                raise HTTPException(404, f"Project {project_id} not found")
            baselines[project_id] = project["default_branch"]
            remotes[project_id] = project["full_name"]
    return {"project_baselines": baselines, "project_remotes": remotes}


def touch_worktree(project_id: str, chat_id: str, *, connection: Any = None) -> None:
    (connection if connection is not None else db).execute(
        "INSERT INTO project_worktree_activity (project_id, chat_id, last_used_at) VALUES (?,?,?) "
        "ON CONFLICT(project_id, chat_id) DO UPDATE SET last_used_at = excluded.last_used_at",
        (project_id, chat_id, time.time()),
    )
