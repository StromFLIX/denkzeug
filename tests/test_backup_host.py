from __future__ import annotations

import os
import shutil
import sqlite3
import time
from pathlib import Path

import pytest

from scripts import backup_host as host


@pytest.fixture
def instance(tmp_path, monkeypatch):
    destination, state = tmp_path / "destination", tmp_path / "state"
    destination.mkdir()
    state.mkdir()
    controller = host.Controller("test-stack", "development", destination, state)
    stack = {"volumes": {name: name for name in host.storage.DATASETS}, "containers": []}
    volumes = {}
    for name in stack["volumes"]:
        directory = tmp_path / name
        directory.mkdir()
        (directory / "marker").write_text(f"before {name}")
        volumes[name] = {"Mountpoint": str(directory)}
    runtime = {"images": {"backend": "initial"}}
    events = []
    monkeypatch.setattr(controller, "inventory", lambda: (stack, volumes, {}, runtime, "v1"))
    monkeypatch.setattr(host, "idle_maintenance", lambda *_: None)
    monkeypatch.setattr(host, "private_directory", lambda path: path.stat())
    monkeypatch.setattr(host, "stop", lambda stack: events.append("stop"))
    monkeypatch.setattr(host, "assert_no_foreign_users", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(host, "dynamic_volumes", lambda *_: {})
    monkeypatch.setattr(host, "volume_inventory", lambda _: volumes)
    monkeypatch.setattr(host.storage, "start", lambda stack: events.append("start"))
    monkeypatch.setattr(host.storage, "health", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(host, "WATERMARK", 0)
    # Use real rsync when installed (or supplied by the test runner).
    monkeypatch.setattr(host, "RSYNC", Path(os.environ.get("TEST_RSYNC", str(host.RSYNC))))
    if not host.RSYNC.exists():

        def copy(src, dst):
            shutil.rmtree(dst)
            shutil.copytree(src, dst, symlinks=True)

        monkeypatch.setattr(host, "transfer", copy)
    return controller, volumes, runtime, events


def create(controller):
    return controller.operate({"action": "create", "backup_id": None})["backup_id"]


def restore(controller, backup_id):
    return controller.operate({"action": "restore", "backup_id": backup_id})


def test_capture_restore_roll_back_and_resume(instance):
    controller, volumes, _, events = instance
    backend = Path(volumes["backend-data"]["Mountpoint"])
    maxio = Path(volumes["maxio-data"]["Mountpoint"])
    db_file = backend / "nautionette.db"
    obj = maxio / "object"
    with sqlite3.connect(db_file) as db:
        db.execute("CREATE TABLE outputs (path TEXT)")
        db.execute("INSERT INTO outputs VALUES ('object')")
    obj.write_bytes(b"original workspace contents")
    backup = create(controller)
    assert events == ["stop", "start"]
    with sqlite3.connect(db_file) as db:
        db.execute("DELETE FROM outputs")
    obj.unlink()
    assert restore(controller, backup)["status"] == "awaiting_resume"
    assert events == ["stop", "start", "stop"]
    with sqlite3.connect(db_file) as db:
        assert db.execute("SELECT path FROM outputs").fetchone() == ("object",)
    assert obj.read_bytes() == b"original workspace contents"
    controller.recover()
    assert events[-1] == "stop"  # A controller restart must not replay restored work.
    controller.host_action("rollback")
    assert not obj.exists()
    with sqlite3.connect(db_file) as db:
        assert db.execute("SELECT count(*) FROM outputs").fetchone() == (0,)
    controller.host_action("resume")
    assert events[-1] == "start"
    assert not (controller.state / "offline.json").exists()


def test_corrupt_or_incompatible_backup_never_stops_services(instance):
    controller, _, runtime, events = instance
    backup = create(controller)
    runtime["images"]["backend"] = "different"
    with pytest.raises(RuntimeError, match="same release"):
        restore(controller, backup)
    (controller.destination / backup / "workflows" / "marker").write_text("tampered")
    with pytest.raises(RuntimeError, match="checksum"):
        restore(controller, backup)
    assert events == ["stop", "start"]


def test_failed_restore_never_restarts_stack_and_keeps_safety_point(instance, monkeypatch):
    controller, _, _, events = instance
    backup = create(controller)

    def fail(*_args):
        raise RuntimeError("interrupted copy")

    monkeypatch.setattr(controller, "apply", fail)
    with pytest.raises(RuntimeError, match="interrupted copy"):
        restore(controller, backup)
    controller.recover()
    assert events == ["stop", "start", "stop"]
    marker = host.read(controller.state, "offline.json")
    assert marker["phase"] == "applying"
    assert controller.verify(marker["safety_id"])[1]["safety"]
    with pytest.raises(RuntimeError, match="roll back first"):
        controller.host_action("resume")


def test_failed_capture_recovers_without_publishing_partial_backup(instance, monkeypatch):
    controller, _, _, events = instance

    def fail(*_args):
        raise RuntimeError("destination full")

    monkeypatch.setattr(host, "transfer", fail)
    with pytest.raises(RuntimeError, match="destination full"):
        create(controller)
    assert events == ["stop", "start"]
    assert list(controller.destination.iterdir()) == []
    assert not (controller.state / "offline.json").exists()


def test_requests_are_bounded_and_retention_runs_only_after_success(instance):
    controller, _, _, _ = instance
    with pytest.raises(ValueError):
        controller.dispatch({"operation": "policy", "payload": {"interval_hours": True, "keep": 1}})
    policy = {"interval_hours": 6, "keep": 1}
    assert controller.dispatch({"operation": "policy", "payload": policy}) == policy
    old = create(controller)
    latest = create(controller)
    assert not (controller.destination / old).exists()
    with pytest.raises(ValueError):
        controller.dispatch({"operation": "job", "payload": {"action": "restore", "backup_id": latest}})
    job = controller.dispatch({"operation": "job", "payload": {"action": "verify", "backup_id": latest}})
    assert job["status"] == "queued"
    with pytest.raises(ValueError, match="already in progress"):
        controller.dispatch({"operation": "job", "payload": {"action": "create"}})
    assert (
        host.Controller(
            controller.app, controller.environment, controller.destination, controller.state
        ).status["job"]
        == job
    )


def test_estimate_groups_dynamic_volumes_without_stopping_services(instance, tmp_path, monkeypatch):
    controller, volumes, _, events = instance
    monkeypatch.setattr(host.storage, "ROOT", tmp_path / "lock")
    for name in ("package", "creative"):
        directory = tmp_path / name
        directory.mkdir()
        volumes[name] = {"Mountpoint": str(directory)}
    monkeypatch.setattr(host.storage, "command", lambda *args, **kwargs: "40\t/volume")
    monkeypatch.setattr(host, "WATERMARK", 10)
    assert controller.dispatch({"operation": "measure", "payload": {}})["status"] == "running"
    deadline = time.monotonic() + 5
    while not controller.wakeup.wait(0.01) and time.monotonic() < deadline:
        pass
    estimate = controller.dispatch({"operation": "estimate", "payload": {}})
    assert estimate["status"] == "ready"
    capacity = estimate["capacity"]
    assert capacity["estimated_bytes"] == 40 * len(volumes)
    assert capacity["required_bytes"] == capacity["estimated_bytes"] + 10
    assert {row["name"]: row["bytes"] for row in capacity["datasets"]}["extension-and-creative-apps"] == 80
    assert events == []


@pytest.mark.parametrize("loses_space_during_drain", [False, True])
def test_capture_rejects_insufficient_space_and_recovers_if_already_stopped(
    instance, monkeypatch, loses_space_during_drain
):
    controller, _, _, events = instance
    monkeypatch.setattr(host.storage, "command", lambda *args, **kwargs: "40\t/volume")
    usage = shutil.disk_usage(controller.destination)
    free = iter([usage.free, 0] if loses_space_during_drain else [0])
    monkeypatch.setattr(host.shutil, "disk_usage", lambda *_: usage._replace(free=next(free)))
    with pytest.raises(host.BackupRejected, match="does not have room"):
        create(controller)
    assert events == (["stop", "start"] if loses_space_during_drain else [])
    assert list(controller.destination.iterdir()) == []
    assert not (controller.state / "offline.json").exists()


def test_fingerprint_covers_hardlink_topology_and_does_not_follow_symlinks(tmp_path):
    obj = tmp_path / "file"
    obj.write_bytes(b"data")
    os.link(obj, tmp_path / "link")
    (tmp_path / "external").symlink_to("/path-that-does-not-exist")
    original = host.fingerprint(tmp_path)
    assert original["bytes"] == 4
    (tmp_path / "link").unlink()
    (tmp_path / "link").write_bytes(b"data")
    assert original != host.fingerprint(tmp_path)
