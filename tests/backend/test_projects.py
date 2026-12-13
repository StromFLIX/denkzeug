import asyncio
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException
from nautionette_backend import projects
from nautionette_backend.db import Database

from .legacy_schema import strip_schema_history


@pytest.fixture(autouse=True)
def project_storage(db, tmp_path, monkeypatch):
    db.execute("DELETE FROM project_leases")
    db.execute("DELETE FROM projects")
    projects._tokens.clear()
    monkeypatch.setattr(projects, "PROJECTS_DIR", tmp_path)


def ready_project(db, full_name="owner/repository", repository_id=123, connection_id="1-2"):
    project_id = f"{repository_id:032x}"
    projects.checkout(project_id).mkdir()
    db.execute(
        "INSERT INTO projects (id, repository_id, full_name, default_branch, status, connection_id) "
        "VALUES (?,?,?,?,?,?)",
        (project_id, repository_id, full_name, "main", "ready", connection_id),
    )
    return project_id


def test_project_settings_are_user_only_and_never_return_private_key(client, anonymous, db):
    projects.save_connection({"app_id": "1", "installation_id": "2", "private_key": "secret", "slug": "app"})
    result = client.get("/api/projects/github-app")
    assert result.json()["configured"] is True
    assert "secret" not in result.text and "private_key" not in result.text
    assert anonymous.get("/api/projects").status_code == 401
    assert anonymous.put("/api/projects/github-app", json={}).status_code == 401


@pytest.mark.parametrize("status", ["ready", "archived", "failed"])
async def test_readding_renamed_repository_preserves_project_and_refreshes_metadata(db, monkeypatch, status):
    project_id = ready_project(db, "StromFLIX/nautionette")
    db.execute("UPDATE projects SET status = ? WHERE id = ?", (status, project_id))
    projects.save_connection({"app_id": "1", "installation_id": "2"})
    token = AsyncMock(return_value="token")
    monkeypatch.setattr(projects, "installation_token", token)
    monkeypatch.setattr(
        projects,
        "github",
        AsyncMock(
            return_value={
                "id": 123,
                "full_name": "StromFLIX/denkzeug",
                "default_branch": "new-default",
            }
        ),
    )
    clone = AsyncMock()
    monkeypatch.setattr(projects, "clone", clone)
    chat = db.create_chat("Existing work", "default")
    directory = projects.PROJECTS_DIR / ".sessions" / project_id / chat["id"]
    directory.mkdir(parents=True)
    (directory / "unfinished.txt").write_text("keep this")
    result = await projects.add_repository("StromFLIX/denkzeug")
    await asyncio.sleep(0)  # Let a failed checkout's retry task run.
    assert result["id"] == project_id
    assert result["full_name"] == "StromFLIX/denkzeug"
    assert result["default_branch"] == "new-default"
    assert len(db.query("SELECT * FROM projects")) == 1
    assert (directory / "unfinished.txt").read_text() == "keep this"
    assert projects.checkout(project_id).is_dir()
    token.assert_any_await(123, "1-2")
    if status == "failed":
        assert result["status"] == "cloning"
        assert clone.call_args.args[0]["full_name"] == "StromFLIX/denkzeug"
    else:
        clone.assert_not_called()
        assert projects.prepare_worktrees(chat["id"], [project_id])["project_remotes"] == {
            project_id: "StromFLIX/denkzeug",
        }


async def test_readding_from_foreign_connection_cannot_rename_existing_project(db, monkeypatch):
    project_id = ready_project(db)
    projects.save_connection({"app_id": "3", "installation_id": "4"})
    monkeypatch.setattr(projects, "installation_token", AsyncMock(return_value="token"))
    monkeypatch.setattr(
        projects,
        "github",
        AsyncMock(
            return_value={
                "id": 123,
                "full_name": "owner/renamed",
                "default_branch": "other",
            }
        ),
    )
    with pytest.raises(HTTPException, match="another GitHub connection"):
        await projects.add_repository("owner/renamed")
    assert (
        db.one("SELECT full_name FROM projects WHERE id = ?", (project_id,))["full_name"]
        == "owner/repository"
    )


def test_selection_requires_ready_checkouts(db):
    project_id = ready_project(db)
    assert projects.selection([project_id, project_id]) == [project_id]
    for selection in (None, "all", ["../escape"], ["missing"], [[]]):
        with pytest.raises(HTTPException):
            projects.selection(selection)
    db.execute("UPDATE projects SET status = 'cloning'")
    with pytest.raises(HTTPException):
        projects.selection([project_id])


@pytest.mark.asyncio
async def test_agents_receive_fresh_repository_scoped_tokens_then_revoke_them(db, monkeypatch):
    selected = ready_project(db)
    ready_project(db, "owner/other", 456)
    projects.save_connection({"app_id": "1", "installation_id": "2"})
    monkeypatch.setattr(projects, "app_jwt", lambda config: "jwt")
    remote = AsyncMock(return_value={"token": "installation-secret", "expires_at": "2099-01-01T00:00:00Z"})
    monkeypatch.setattr(projects, "github", remote)
    credentials = await projects.agent_credentials([selected])
    assert credentials == [
        {
            "full_name": "owner/repository",
            "token": "installation-secret",
            "expires_at": "2099-01-01T00:00:00Z",
        }
    ]
    assert remote.call_args.kwargs["json"]["repository_ids"] == [123]
    await projects.agent_credentials([selected])
    assert remote.await_count == 2
    await projects.revoke_credentials(credentials)
    remote.assert_awaited_with("DELETE", "/installation/token", "installation-secret")


async def test_issuance_overlaps_with_a_bounded_batch_and_keeps_selection_order(db, monkeypatch):
    ids = [ready_project(db, f"owner/repo-{i}", i) for i in range(1, 7)]
    started = asyncio.Queue()
    release = {i: asyncio.Event() for i in range(1, 7)}
    finished = asyncio.Queue()

    async def issue(repo, connection):
        assert connection == "1-2"
        started.put_nowait(repo)
        await release[repo].wait()
        finished.put_nowait(repo)
        return {"token": f"token-{repo}", "expires_at": "2099-01-01T00:00:00Z"}

    monkeypatch.setattr(projects, "installation_access", issue)
    task = asyncio.create_task(projects.agent_credentials(ids))
    try:
        async with asyncio.timeout(5):
            batch = [await started.get() for _ in range(4)]
            assert batch == [1, 2, 3, 4]
            for repo in reversed(batch[1:]):
                release[repo].set()
                assert await finished.get() == repo
            assert started.empty()
            release[1].set()
            assert [await started.get() for _ in range(2)] == [5, 6]
            release[5].set()
            release[6].set()
            assert [item["full_name"] for item in await task] == [f"owner/repo-{i}" for i in range(1, 7)]
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


async def test_cancelling_batch_joins_requests_before_revoking_observed_tokens(db, monkeypatch):
    first = ready_project(db)
    second = ready_project(db, "owner/other", 456)
    pending = asyncio.Event()
    cancelled = asyncio.Event()
    access = {"token": "first-token", "expires_at": "2099-01-01T00:00:00Z"}

    async def issue(repo, _connection):
        if repo == 123:
            return access
        pending.set()
        try:
            await asyncio.Future()
        finally:
            cancelled.set()

    monkeypatch.setattr(projects, "installation_access", issue)
    revoke = AsyncMock()
    monkeypatch.setattr(projects, "revoke_credentials", revoke)
    task = asyncio.create_task(projects.agent_credentials([first, second]))
    try:
        await asyncio.wait_for(pending.wait(), 5)
    finally:
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    assert cancelled.is_set()
    revoke.assert_awaited_once_with([{"full_name": "owner/repository", **access}])


@pytest.mark.parametrize("cancelled", [False, True])
async def test_failed_or_cancelled_batch_revokes_partially_issued_tokens(db, monkeypatch, cancelled):
    first = ready_project(db)
    second = ready_project(db, "owner/other", 456)
    access = {"token": "first-token", "expires_at": "2099-01-01T00:00:00Z"}
    error = asyncio.CancelledError() if cancelled else HTTPException(502, "GitHub unavailable")
    monkeypatch.setattr(projects, "installation_access", AsyncMock(side_effect=[access, error]))
    revoke = AsyncMock()
    monkeypatch.setattr(projects, "revoke_credentials", revoke)
    with pytest.raises(type(error)):
        await projects.agent_credentials([first, second])
    revoke.assert_awaited_once_with([{"full_name": "owner/repository", **access}])


def test_message_selection_is_idempotent_and_allows_concurrent_chats(db):
    project_id = ready_project(db)
    first = db.create_chat("First", "default")
    second = db.create_chat("Second", "default")
    message, created = db.accept_chat_message(first["id"], "edit", "turn", [project_id])
    assert created and message["meta"]["project_ids"] == [project_id]
    assert db.accept_chat_message(first["id"], "edit", "turn", [project_id])[1] is False
    with pytest.raises(ValueError):
        db.accept_chat_message(first["id"], "edit", "turn", [])
    assert db.accept_chat_message(second["id"], "edit", "other", [project_id])[1] is True
    assert len(db.query("SELECT * FROM project_leases")) == 2
    db.finish_chat_turn("turn", "done", {})
    assert db.accept_chat_message(second["id"], "edit", "other", [project_id])[1] is False
    assert len(db.query("SELECT * FROM project_leases")) == 1


def test_worktree_paths_are_per_chat_and_retained_between_turns(db):
    project_id = ready_project(db)
    first = db.create_chat("First", "default")
    second = db.create_chat("Second", "default")
    for chat in (first, second):
        assert projects.prepare_worktrees(chat["id"], [project_id]) == {
            "project_baselines": {project_id: "main"},
            "project_remotes": {project_id: "owner/repository"},
        }
    first_path = projects.PROJECTS_DIR / ".sessions" / project_id / first["id"]
    second_path = projects.PROJECTS_DIR / ".sessions" / project_id / second["id"]
    (first_path / "change.txt").write_text("unfinished")
    projects.prepare_worktrees(first["id"], [project_id])
    assert (first_path / "change.txt").read_text() == "unfinished"
    assert not (second_path / "change.txt").exists()


def test_chat_job_contains_only_selected_projects_and_retry_is_stable(client, db, broker, monkeypatch):
    monkeypatch.setattr(projects, "agent_credentials", AsyncMock(return_value=[]))
    project_id = ready_project(db)
    created = client.post("/api/chats", json={"project_ids": [project_id]}).json()
    assert created["project_ids"] == [project_id]
    endpoint = f"/api/chats/{created['id']}/messages"
    response = client.post(endpoint, json={"text": "edit", "message_id": "turn"})
    assert response.status_code == 200
    job = broker.jobs[-1]
    assert job["project_ids"] == [project_id]
    assert "internet_allowed" not in job
    assert "not automatically for gh, curl, or MCP GitHub tools" in job["system_prompt"]
    assert (
        "A GitHub API or MCP 403 does not establish that Git push lacks write access" in job["system_prompt"]
    )
    assert "Use Git directly with the configured HTTPS origin" in job["system_prompt"]
    assert "request_internet_access" not in job["system_prompt"]
    assert "After approval" not in job["system_prompt"]
    message = db.list_messages(created["id"])[0]
    assert message["meta"]["project_ids"] == [project_id]
    assert client.get(f"/api/chats/{created['id']}").json()["chat"]["project_ids"] == [project_id]
    assert client.post(endpoint, json={"text": "continue", "message_id": "follow-up"}).status_code == 200
    assert broker.jobs[-1]["project_ids"] == [project_id]
    assert client.patch(f"/api/chats/{created['id']}", json={"project_ids": []}).status_code == 200
    assert client.post(endpoint, json={"text": "edit", "message_id": "turn"}).status_code == 200
    assert client.get(f"/api/chats/{created['id']}").json()["chat"]["project_ids"] == []
    assert (
        client.post(endpoint, json={"text": "without projects", "message_id": "cleared"}).status_code == 200
    )
    assert broker.jobs[-1]["project_ids"] == []
    assert (
        client.post(endpoint, json={"text": "edit", "message_id": "turn", "project_ids": []}).status_code
        == 422
    )


def test_archiving_keeps_working_tree_and_refuses_busy_projects(client, db):
    project_id = ready_project(db)
    chat = db.create_chat("Projects", "default")
    db.accept_chat_message(chat["id"], "edit", "turn")
    db.execute("INSERT INTO project_leases VALUES (?,?)", (project_id, "turn"))
    assert client.delete(f"/api/projects/{project_id}").status_code == 409
    db.execute("DELETE FROM project_leases")
    assert client.delete(f"/api/projects/{project_id}").status_code == 200
    assert client.get("/api/projects").json() == {"projects": []}
    assert projects.checkout(project_id).is_dir()


@pytest.mark.asyncio
async def test_installation_tokens_are_repository_scoped_and_refreshed(db, monkeypatch):
    projects.save_connection({"app_id": "1", "installation_id": "2"})
    monkeypatch.setattr(projects, "app_jwt", lambda config: "jwt")
    remote = AsyncMock(return_value={"token": "installation-secret"})
    monkeypatch.setattr(projects, "github", remote)
    assert await projects.installation_token(123) == "installation-secret"
    assert remote.call_args.kwargs["json"] == {"permissions": {"contents": "write"}, "repository_ids": [123]}
    await projects.installation_token(123)
    assert remote.await_count == 1
    projects._tokens[("1-2", 123)] = ("old", 0)
    await projects.installation_token(123)
    assert remote.await_count == 2


def test_old_exclusive_reservations_migrate_without_losing_data(tmp_path):
    path = str(tmp_path / "migration.db")
    database = Database(path)
    database.execute("DROP TABLE project_leases")
    database.execute(
        "CREATE TABLE project_leases (project_id TEXT PRIMARY KEY REFERENCES projects(id), "
        "turn_id TEXT NOT NULL REFERENCES chat_turns(id) ON DELETE CASCADE)"
    )
    project_id = "a" * 32
    database.execute(
        "INSERT INTO projects (id, repository_id, full_name, default_branch, status, error) "
        "VALUES (?,?,?,?,?,?)",
        (project_id, 1, "owner/repo", "main", "ready", ""),
    )
    first = database.create_chat("First", "default")
    second = database.create_chat("Second", "default")
    database.accept_chat_message(first["id"], "edit", "turn", [project_id])
    strip_schema_history(database)
    database._conn.close()
    migrated = Database(path)
    try:
        assert migrated.query("SELECT * FROM project_leases") == [
            {"project_id": project_id, "turn_id": "turn"}
        ]
        assert migrated.accept_chat_message(second["id"], "edit", "other", [project_id])[1] is True
    finally:
        migrated._conn.close()
