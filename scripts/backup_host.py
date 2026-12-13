"""Opt-in filesystem backup controller. Run as a dedicated root systemd service on the Docker host."""

from __future__ import annotations

import argparse
import fcntl
import hashlib
import hmac
import json
import os
import re
import shutil
import socket
import socketserver
import stat
import struct
import threading
import time
import traceback
import uuid
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal, TypedDict

from scripts import staging_refresh_host as storage
from scripts import temporal_deploy_host as maintenance

ID = re.compile(r"[a-f0-9]{32}")
DEPLOYMENT = "nautionette.deployment"
BACKEND_UID = 10001
WATERMARK = 512 * 1024 * 1024
RSYNC = Path("/usr/bin/rsync")


class BackupRejected(RuntimeError):
    """An explicit, credential-free error safe to display to the administrator."""


class DatasetSize(TypedDict):
    name: str
    bytes: int


class Capacity(TypedDict):
    datasets: list[DatasetSize]
    estimated_bytes: int
    required_bytes: int
    available_bytes: int


class Estimate(TypedDict):
    status: Literal["idle", "running", "ready", "failed"]
    capacity: Capacity | None
    message: str


def write(path, name, value):
    temporary = path / (name + ".tmp")
    with temporary.open("w") as stream:
        json.dump(value, stream, sort_keys=True)
        stream.flush()
        os.fsync(stream.fileno())
    temporary.replace(path / name)
    sync_directory(path)


def sync_directory(path):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def read(path, name):
    return json.loads((path / name).read_text())


def timestamp():
    return datetime.now(UTC).isoformat()


def private_directory(path):
    if not path.is_absolute() or path.resolve() != path:
        raise ValueError("Use an absolute directory without symlinks")
    info = path.stat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o077:
        raise ValueError("Backup/state directories must be private and owned by root")
    for parent in path.parents:
        info = parent.stat()
        if info.st_uid != 0 or info.st_mode & 0o022:
            raise ValueError("Backup/state directory ancestors must be controlled by root")


def fingerprint(root):
    """Hash content, paths and Unix metadata without traversing symlinks."""
    digest = hashlib.sha256()
    size = 0
    inodes = {}
    pending = [root]
    while pending:
        path = pending.pop()
        relative = str(path.relative_to(root))
        info = path.lstat()
        if stat.S_ISDIR(info.st_mode):
            pending.extend(sorted(path.iterdir(), reverse=True))
            value = ""
        elif stat.S_ISLNK(info.st_mode):
            value = os.readlink(path)
        elif stat.S_ISREG(info.st_mode):
            inode = info.st_dev, info.st_ino
            if inode in inodes:
                value = ["hardlink", inodes[inode]]
            else:
                inodes[inode] = relative
                size += info.st_size
                value = ["file", storage.digest(path)]
        else:
            raise RuntimeError("Unexpected special file in backup dataset")
        attrs = {
            name: os.getxattr(path, name, follow_symlinks=False).hex()
            for name in sorted(os.listxattr(path, follow_symlinks=False))
        }
        digest.update(json.dumps([relative, info.st_mode, info.st_uid, info.st_gid, attrs, value]).encode())
        digest.update(b"\n")
    return {"sha256": digest.hexdigest(), "bytes": size}


def transfer(source, destination):
    # Both paths come from root-controlled config or validated local Docker volumes.
    storage.command(
        str(RSYNC),
        "-aHAXS",
        "--checksum",
        "--numeric-ids",
        "--delete",
        "--",
        str(source) + "/",
        str(destination) + "/",
        timeout=7200,
    )


def volume_inventory(names):
    volumes = json.loads(storage.docker("volume", "inspect", *names))
    if {v["Name"] for v in volumes} != set(names):
        raise RuntimeError("Volume inventory changed")
    for v in volumes:
        path = Path(v["Mountpoint"])
        if (
            v["Driver"] != "local"
            or v.get("Options")
            or path.name != "_data"
            or path.parent.name != v["Name"]
            or path.resolve() != path
            or not path.is_dir()
        ):
            raise RuntimeError("Only ordinary local Docker volumes are supported")
    return {v["Name"]: v for v in volumes}


def dynamic_volumes(namespace):
    names = storage.docker("volume", "ls", "-q", "--filter", f"label={DEPLOYMENT}={namespace}").splitlines()
    entries = volume_inventory(names) if names else {}
    return {
        name: v
        for name, v in entries.items()
        if name.startswith(("nautionette-package-", "nautionette-artcraft-"))
    }


def assert_no_foreign_users(stack, names, *, stopped=False):
    owned = {row["id"] for row in stack["containers"]}
    for row in storage.containers():
        active = row["State"]["Status"] in {"running", "paused", "restarting", "created"}
        if active and storage.mounted(row) & names and (stopped or row["Id"] not in owned):
            raise RuntimeError("A job or another container is using the backup volumes")


def stop(stack):
    # Stop backend admission while its dependencies are still serving. Unstarted
    # work can remain queued in Temporal; external effects must be reviewed at restore.
    order = (
        "backend",
        "docker-broker",
        "worker",
        "agentgateway",
        "workflow-mcp",
        "temporal",
        "maxio",
        "postgres",
    )
    stack = {**stack, "containers": [r for r in stack["containers"] if r["service"] in order]}
    for row in stack["containers"]:
        storage.docker("update", "--restart=no", row["id"])
    for service in order:
        for row in stack["containers"]:
            if row["service"] != service:
                continue
            grace = 90
            if service == "backend":
                info = json.loads(storage.docker("inspect", row["id"]))[0]
                drain = int(storage.env(info).get("BACKEND_CHAT_DRAIN_SECONDS", "3600"))
                if not 0 <= drain <= 3600:
                    raise RuntimeError("Unsupported backend drain timeout")
                grace = max(grace, drain + 120)
            signal = ["--signal", "SIGINT"] if service == "maxio" else []
            storage.docker("stop", *signal, "--time", str(grace), row["id"], timeout=grace + 30)
            state = json.loads(storage.docker("inspect", row["id"]))[0]["State"]
            if state["Running"] or state.get("ExitCode") == 137:
                raise RuntimeError("A service did not stop cleanly")


def idle_maintenance(app):
    refresh = storage.ROOT / "active-run"
    if refresh.exists():
        path = storage.ROOT / "runs" / storage.checked_id(refresh.read_text().strip())
        if storage.load(path)["status"] not in {"completed", "failed", "launch_failed"}:
            raise RuntimeError("Staging refresh is unfinished")
    temporal = maintenance.ROOT / ("active-" + app)
    if temporal.exists():
        path = maintenance.ROOT / "runs" / storage.checked_id(temporal.read_text().strip())
        state = maintenance.load(path)
        if state["status"] != "completed" and not state.get("safe_to_retry"):
            raise RuntimeError("Temporal deployment is unfinished")


class Controller:
    def __init__(self, app, environment, destination, state, required_mount=None):
        self.app = app
        self.environment = environment
        self.destination = destination
        self.state = state
        self.required_mount = required_mount
        self.mutex = threading.Lock()
        self.wakeup = threading.Event()
        self.estimate: Estimate = {"status": "idle", "capacity": None, "message": ""}
        self.status = (
            read(state, "status.json")
            if (state / "status.json").exists()
            else {
                "policy": {"interval_hours": 0, "keep": 7},
                "backups": [],
                "job": None,
                "last_verified_at": None,
                "next_at": 0,
            }
        )

    def save(self, **changes):
        with self.mutex:
            self._save(**changes)

    def _save(self, **changes):
        updated = {**self.status, **changes}
        write(self.state, "status.json", updated)
        self.status = updated

    def check_destination(self):
        private_directory(self.destination)
        if self.required_mount is not None and not self.required_mount.is_mount():
            raise BackupRejected("The configured backup filesystem is not mounted.")

    def capacity(self, core: dict[str, str], volumes: dict[str, dict[str, str]]) -> Capacity:
        self.check_destination()
        by_volume = {volume: dataset for dataset, volume in core.items()}
        sizes: dict[str, int] = {}
        for name, volume in volumes.items():
            mount = Path(volume["Mountpoint"])
            if self.destination.is_relative_to(mount):
                raise BackupRejected("The backup repository cannot be inside an application volume.")
            # Apparent size counts sparse regions conservatively. Allocated size also
            # accounts for files that take up more disk than their apparent length.
            size = max(
                int(storage.command("/usr/bin/du", "-s", flag, "--", str(mount), timeout=600).split()[0])
                for flag in ("--bytes", "--block-size=1")
            )
            label = by_volume.get(name, "extension-and-creative-apps")
            sizes[label] = sizes.get(label, 0) + size
        self.check_destination()
        total = sum(sizes.values())
        return {
            "datasets": [{"name": name, "bytes": size} for name, size in sorted(sizes.items())],
            "estimated_bytes": total,
            "required_bytes": total + WATERMARK,
            "available_bytes": shutil.disk_usage(self.destination).free,
        }

    def require_capacity(self, core: dict[str, str], volumes: dict[str, dict[str, str]]) -> int:
        capacity = self.capacity(core, volumes)
        if capacity["available_bytes"] < capacity["required_bytes"]:
            raise BackupRejected("The backup destination does not have room for another full backup.")
        return capacity["required_bytes"]

    def require_restore_capacity(self, volumes: dict[str, dict[str, str]], size: int, required: int) -> None:
        destination_device = self.destination.stat().st_dev
        for volume in volumes.values():
            mount = Path(volume["Mountpoint"])
            reserve = required if mount.stat().st_dev == destination_device else WATERMARK
            if shutil.disk_usage(mount).free < size + reserve:
                raise BackupRejected(
                    "The app filesystem does not have room for the restore and its safety backup."
                )

    def measure_capacity(self) -> None:
        try:
            with maintenance_lock(blocking=False):
                idle_maintenance(self.app)
                stack, volumes, *_ = self.inventory()
                capacity = self.capacity(stack["volumes"], volumes)
            estimate: Estimate = {"status": "ready", "capacity": capacity, "message": ""}
        except BackupRejected as exc:
            estimate = {"status": "failed", "capacity": None, "message": str(exc)}
        except BlockingIOError:
            estimate = {
                "status": "failed",
                "capacity": None,
                "message": "Host maintenance is busy. Try again shortly.",
            }
        except Exception:
            traceback.print_exc()
            estimate = {
                "status": "failed",
                "capacity": None,
                "message": "Could not estimate backup size. Ask the host operator to check the service.",
            }
        with self.mutex:
            self.estimate = estimate
            self.wakeup.set()

    def point(self, backup_id):
        if not isinstance(backup_id, str) or not ID.fullmatch(backup_id):
            raise ValueError("Invalid backup ID")
        path = self.destination / backup_id
        private_directory(path)
        manifest = read(path, "manifest.json")
        if (
            manifest["format"] != 1
            or manifest["id"] != backup_id
            or manifest["app"] != self.app
            or manifest["environment"] != self.environment
            or set(manifest["core"]) != set(storage.DATASETS)
            or len(set(manifest["core"].values())) != len(storage.DATASETS)
            or set(manifest["datasets"]) != set(manifest["core"].values()) | set(manifest["dynamic"])
        ):
            raise ValueError("Backup belongs to another stack or format")
        for name in manifest["datasets"]:
            storage.checked_id(name)
            dataset = path / name
            if not stat.S_ISDIR(dataset.lstat().st_mode):
                raise ValueError("Backup dataset must be a directory, not a symlink or file")
        return path, manifest

    def catalog(self):
        try:
            self.check_destination()
            points = sorted(p.name for p in self.destination.iterdir() if ID.fullmatch(p.name))
        except (OSError, ValueError, RuntimeError):
            self.save(backups=[])
            return
        backups = []
        for backup_id in points:
            try:
                _, manifest = self.point(backup_id)
                backups.append({k: manifest[k] for k in ("id", "created_at", "bytes", "release")})
            except (OSError, ValueError, KeyError, TypeError):
                continue  # Not a usable restore point for this installation.
        self.save(backups=sorted(backups, key=lambda row: row["created_at"], reverse=True)[:180])

    def enqueue(self, payload):
        action = payload["action"]
        backup_id = payload.get("backup_id")
        if action not in {"create", "verify", "restore"} or (action == "create") != (backup_id is None):
            raise ValueError("Invalid request")
        if (action == "restore") != (payload.get("confirmation") == "RESTORE"):
            raise ValueError("Restore confirmation is required")
        current = self.status["job"]
        if (self.state / "offline.json").exists() or (
            current and current["status"] in {"queued", "running", "awaiting_resume"}
        ):
            raise ValueError("A backup job is already in progress")
        if backup_id is not None and not any(v["id"] == backup_id for v in self.status["backups"]):
            raise ValueError("Unknown backup")
        job = {
            "id": uuid.uuid4().hex,
            "action": action,
            "status": "queued",
            "backup_id": backup_id,
            "message": "Waiting for the host controller.",
        }
        self._save(job=job)
        self.wakeup.set()
        return job

    def dispatch(self, request):
        operation, payload = request["operation"], request["payload"]
        with self.mutex:
            if operation == "overview":
                return {
                    "available": True,
                    "supports_estimates": True,
                    "destination": str(self.destination),
                    **{key: self.status[key] for key in ("policy", "backups", "job", "last_verified_at")},
                }
            if operation == "estimate":
                return self.estimate
            if operation == "measure":
                job = self.status["job"]
                if (self.state / "offline.json").exists() or (
                    job and job["status"] in {"queued", "running", "awaiting_resume"}
                ):
                    raise ValueError("A backup job is already in progress")
                if self.estimate["status"] != "running":
                    self.estimate = {"status": "running", "capacity": None, "message": ""}
                    threading.Thread(target=self.measure_capacity, daemon=True).start()
                return self.estimate
            if operation == "policy":
                interval, keep = payload["interval_hours"], payload["keep"]
                if (
                    type(interval) is not int
                    or type(keep) is not int
                    or not 0 <= interval <= 720
                    or not 1 <= keep <= 90
                ):
                    raise ValueError("Invalid retention or interval")
                policy = {"interval_hours": interval, "keep": keep}
                self._save(policy=policy, next_at=time.time() + interval * 3600)
                self.wakeup.set()
                return policy
            if operation == "job":
                return self.enqueue(payload)
        raise ValueError("Unknown request")

    def inventory(self):
        rows = storage.containers()
        stack = storage.inventory(rows, self.app, self.environment)
        owned = {entry["id"] for entry in stack["containers"]}
        members = [row for row in rows if row["Id"] in owned]
        images = {storage.service(row): row["Image"] for row in members}
        if any(images[storage.service(row)] != row["Image"] for row in members):
            raise RuntimeError("Stack workers are using mixed image revisions")
        envs = {storage.service(row): storage.env(row) for row in members}
        backend = envs["backend"]
        fence = maintenance.current_fence(stack, self.app)
        if fence is not None and (fence[0] != backend.get("APP_VERSION") or fence[1] != "completed"):
            raise RuntimeError("Wait until the current deployment is verified")
        dynamic = dynamic_volumes(stack["volumes"]["workflows"])
        volumes = volume_inventory([*stack["volumes"].values(), *dynamic])
        assert_no_foreign_users(stack, set(volumes))
        identity = {
            "postgres": [
                envs["postgres"].get(k) for k in ("POSTGRES_USER", "POSTGRES_PASSWORD", "POSTGRES_DB")
            ],
            "maxio": [
                envs["maxio"].get(k) for k in ("MAXIO_DEFAULT_BUCKETS", "MAXIO_MASTER_KEY", "MAXIO_REGION")
            ],
            "temporal": [backend.get(k) for k in ("TEMPORAL_NAMESPACE", "TEMPORAL_TASK_QUEUE")],
        }
        key_file = self.state / "identity.key"
        if not key_file.exists():
            with key_file.open("xb") as stream:
                stream.write(os.urandom(32))
                stream.flush()
                os.fsync(stream.fileno())
            sync_directory(self.state)
        runtime = {
            "commit": backend.get("APP_VERSION", "dev"),
            "images": images,
            "temporal_fence": fence,
            "storage_identity": hmac.digest(
                key_file.read_bytes(), json.dumps(identity).encode(), "sha256"
            ).hex(),
        }
        release = backend.get("APP_RELEASE_TAG") or runtime["commit"]
        if not re.fullmatch(r"[a-zA-Z0-9.+_-]{1,100}", release):
            raise RuntimeError("Invalid stack release identity")
        return stack, volumes, dynamic, runtime, release

    def capture(self, backup_id, stack, volumes, dynamic, runtime, release, *, safety=False):
        incoming = self.destination / (".partial-" + backup_id)
        incoming.mkdir(mode=0o700)
        try:
            datasets = {}
            for name, volume in sorted(volumes.items()):
                source, target = Path(volume["Mountpoint"]), incoming / name
                target.mkdir(mode=0o700)
                transfer(source, target)
                digest = fingerprint(target)
                if digest != fingerprint(source):
                    raise RuntimeError("Backup content verification failed")
                datasets[name] = digest
            manifest = {
                "format": 1,
                "id": backup_id,
                "app": self.app,
                "environment": self.environment,
                "created_at": timestamp(),
                "bytes": sum(v["bytes"] for v in datasets.values()),
                "release": release,
                "runtime": runtime,
                "core": stack["volumes"],
                "datasets": datasets,
                "dynamic": {name: v["Labels"] for name, v in dynamic.items()},
                "safety": safety,
            }
            os.sync()
            write(incoming, "manifest.json", manifest)
            incoming.rename(self.destination / backup_id)
            sync_directory(self.destination)
        finally:
            if incoming.exists():
                shutil.rmtree(incoming)

    def verify(self, backup_id):
        try:
            path, manifest = self.point(backup_id)
        except (OSError, ValueError, KeyError, TypeError):
            raise BackupRejected(
                "The backup is missing, incomplete or belongs to another instance."
            ) from None
        for name, expected in manifest["datasets"].items():
            if fingerprint(path / name) != expected:
                raise BackupRejected("Backup checksum mismatch. The backup was not applied.")
        return path, manifest

    def apply(self, path, manifest, volumes):
        for name, expected in manifest["datasets"].items():
            target = Path(volumes[name]["Mountpoint"])
            transfer(path / name, target)
            if fingerprint(target) != expected:
                raise RuntimeError("Restored volume does not match its backup")
        os.sync()

    def recover(self):
        marker = self.state / "offline.json"
        if not marker.exists():
            return
        recovery = read(self.state, marker.name)
        if recovery["phase"] != "capture":
            return  # Never start a half-restored stack, even after reboot.
        storage.start(recovery["stack"])
        storage.health(recovery["stack"], self.environment)
        marker.unlink()
        sync_directory(self.state)

    def prune(self):
        with self.mutex:
            keep = self.status["policy"]["keep"]
            backups = self.status["backups"]
        ordinary = []
        for backup in backups:
            path, manifest = self.point(backup["id"])
            if not manifest.get("safety"):
                ordinary.append(path)
        for path in ordinary[keep:]:
            shutil.rmtree(path)
        sync_directory(self.destination)

    def operate(self, job):
        action, backup_id = job["action"], job["backup_id"]
        self.check_destination()
        if action == "verify":
            self.verify(backup_id)
            self.save(last_verified_at=timestamp())
            return {
                **job,
                "status": "succeeded",
                "message": "Backup checksums match. No restore was performed.",
            }
        idle_maintenance(self.app)
        stack, volumes, dynamic, runtime, release = self.inventory()
        storage.health(stack, self.environment, attempts=1)
        source = None
        if action == "restore":
            source, manifest = self.verify(backup_id)
            if manifest["runtime"] != runtime or manifest["core"] != stack["volumes"]:
                raise BackupRejected(
                    "Restore requires the same release, images, storage settings and volumes."
                )
            if any(
                name not in dynamic or dynamic[name].get("Labels") != labels
                for name, labels in manifest["dynamic"].items()
            ):
                raise BackupRejected(
                    "Required extension or creative app volumes are missing or have changed."
                )
        required = self.require_capacity(stack["volumes"], volumes)
        if source is not None:
            self.require_restore_capacity(volumes, manifest["bytes"], required)
        snapshot = uuid.uuid4().hex
        recovery = {
            "phase": "capture",
            "stack": stack,
            "safety_id": snapshot if source else None,
            "target_id": backup_id,
        }
        write(self.state, "offline.json", recovery)
        try:
            stop(stack)
            assert_no_foreign_users(stack, set(volumes), stopped=True)
            if set(dynamic_volumes(stack["volumes"]["workflows"])) != set(dynamic):
                raise RuntimeError("Artifact set changed during shutdown")
            required = self.require_capacity(stack["volumes"], volumes)
            if source is not None:
                self.require_restore_capacity(volumes, manifest["bytes"], required)
            assert_no_foreign_users(stack, set(volumes), stopped=True)
            self.capture(snapshot, stack, volumes, dynamic, runtime, release, safety=source is not None)
            if source is not None:
                assert_no_foreign_users(stack, set(volumes), stopped=True)
                write(self.state, "offline.json", {**recovery, "phase": "applying"})
                self.apply(source, manifest, volumes)
                write(self.state, "offline.json", {**recovery, "phase": "restored"})
                return {
                    **job,
                    "status": "awaiting_resume",
                    "message": "Data restored. Review workflow replay on the host before resuming.",
                }
        finally:
            self.recover()
        self.catalog()
        self.prune()
        return {
            **job,
            "backup_id": snapshot,
            "status": "succeeded",
            "message": "Backup saved and checked against the stopped volumes.",
        }

    def host_action(self, action):
        recovery = read(self.state, "offline.json")
        if action == "resume" and recovery["phase"] not in {"restored", "rolled_back", "resuming"}:
            raise RuntimeError("Restore is incomplete; roll back first")
        stack = recovery["stack"]
        if action == "rollback":
            if recovery["phase"] not in {"applying", "restored", "rolled_back"}:
                raise RuntimeError("Cannot roll back once any restored service may have started")
            self.check_destination()
            path, manifest = self.verify(recovery["safety_id"])
            volumes = volume_inventory(list(manifest["datasets"]))
            assert_no_foreign_users(stack, set(volumes), stopped=True)
            write(self.state, "offline.json", {**recovery, "phase": "applying"})
            self.apply(path, manifest, volumes)
            write(self.state, "offline.json", {**recovery, "phase": "rolled_back"})
            return
        rolled_back = recovery.get("rolled_back", recovery["phase"] == "rolled_back")
        write(self.state, "offline.json", {**recovery, "phase": "resuming", "rolled_back": rolled_back})
        storage.start(stack)
        storage.health(stack, self.environment)
        (self.state / "offline.json").unlink()
        sync_directory(self.state)
        job = self.status["job"]
        if job:
            self.save(
                job={
                    **job,
                    "status": "failed" if rolled_back else "succeeded",
                    "message": "Safety backup restored; instance resumed."
                    if rolled_back
                    else "Instance resumed after restoring the backup.",
                }
            )

    def discard_incomplete_captures(self):
        try:
            self.check_destination()
        except (OSError, ValueError, RuntimeError):
            return
        for path in self.destination.iterdir():
            if path.name.startswith(".partial-") and ID.fullmatch(path.name.removeprefix(".partial-")):
                private_directory(path)
                shutil.rmtree(path)

    def serve_jobs(self):
        with maintenance_lock():
            self.recover()
            self.discard_incomplete_captures()
        self.catalog()
        if self.status["job"] and self.status["job"]["status"] == "running":
            self.save(
                job={
                    **self.status["job"],
                    "status": "failed",
                    "message": "Controller interrupted. Check the host for recovery instructions.",
                }
            )
        while True:
            self.wakeup.wait(10)
            self.wakeup.clear()
            with self.mutex:
                interval = self.status["policy"]["interval_hours"]
                job = self.status["job"]
                offline = (self.state / "offline.json").exists()
                if (
                    not offline
                    and interval
                    and time.time() >= self.status["next_at"]
                    and (not job or job["status"] not in {"queued", "running", "awaiting_resume"})
                ):
                    job = self.enqueue({"action": "create"})
                if offline or self.estimate["status"] == "running" or not job or job["status"] != "queued":
                    continue
                self._save(
                    job={**job, "status": "running", "message": "Host operation in progress."},
                    next_at=time.time() + interval * 3600
                    if job["action"] == "create"
                    else self.status["next_at"],
                )
            try:
                with maintenance_lock():
                    result = self.operate(job)
            except BackupRejected as exc:
                result = {**job, "status": "failed", "message": str(exc)}
            except Exception:
                traceback.print_exc()
                result = {
                    **job,
                    "status": "failed",
                    "message": "Host operation failed. Check the backup service journal.",
                }
            self.catalog()
            self.save(job=result)


@contextmanager
def maintenance_lock(*, blocking: bool = True):
    storage.ROOT.mkdir(mode=0o700, exist_ok=True)
    with (storage.ROOT / "refresh.lock").open("a") as file:
        fcntl.flock(file, fcntl.LOCK_EX if blocking else fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield


class Handler(socketserver.StreamRequestHandler):
    def handle(self):
        self.request.settimeout(2)
        peer = self.request.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize("3i"))
        _, uid, _ = struct.unpack("3i", peer)
        if uid not in {0, BACKEND_UID}:
            return
        try:
            line = self.rfile.readline(8193)
            if len(line) > 8192 or not line.endswith(b"\n"):
                return
            result = {"result": self.server.controller.dispatch(json.loads(line))}
        except (ValueError, KeyError, TypeError):
            result = {"error": "Invalid request or controller busy"}
        self.wfile.write(json.dumps(result).encode() + b"\n")


class Server(socketserver.UnixStreamServer):
    def __init__(self, path, controller):
        self.controller = controller
        super().__init__(str(path), Handler)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("serve", "status", "resume", "rollback"))
    parser.add_argument("--app", required=True, help="Docker Compose project label")
    parser.add_argument("--environment", required=True, choices=("production", "staging", "development"))
    parser.add_argument("--destination", type=Path, required=True)
    parser.add_argument(
        "--control", type=Path, required=True, help="Dedicated directory bind-mounted into only this backend"
    )
    parser.add_argument("--require-mount", type=Path, help="Refuse backups if this filesystem is not mounted")
    args = parser.parse_args()
    if os.geteuid() != 0:
        parser.error("The backup controller must run on the Docker host as root")
    os.umask(0o077)
    if not args.destination.is_absolute() or (
        args.require_mount is not None
        and (
            args.require_mount.resolve() != args.require_mount
            or not args.destination.is_relative_to(args.require_mount)
        )
    ):
        parser.error("Use an absolute destination; --require-mount must contain that destination")
    app = storage.checked_id(args.app)
    state = storage.ROOT / "backups" / app
    state.mkdir(parents=True, exist_ok=True, mode=0o700)
    private_directory(state)
    if args.action == "status":
        status = read(state, "status.json")
        offline = read(state, "offline.json") if (state / "offline.json").exists() else {}
        print(
            json.dumps(
                {"job": status["job"], "phase": offline.get("phase"), "safety_id": offline.get("safety_id")}
            )
        )
        return
    with (state / "controller.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        controller = Controller(app, args.environment, args.destination, state, args.require_mount)
        if args.action != "serve":
            with maintenance_lock():
                controller.host_action(args.action)
            return
        info = args.control.stat()
        if (
            not args.control.is_absolute()
            or args.control.resolve() != args.control
            or (info.st_uid, info.st_gid, stat.S_IMODE(info.st_mode)) != (0, BACKEND_UID, 0o750)
        ):
            raise RuntimeError("The socket directory must be root:10001 mode 0750")
        for parent in args.control.parents:
            parent_info = parent.stat()
            if parent_info.st_uid != 0 or parent_info.st_mode & 0o022:
                raise RuntimeError("The socket directory must have trusted ancestors")
        path = args.control / "control.sock"
        path.unlink(missing_ok=True)
        with Server(path, controller) as server:
            os.chown(path, 0, BACKEND_UID)
            os.chmod(path, 0o660)
            threading.Thread(target=server.serve_forever, daemon=True).start()
            controller.serve_jobs()


if __name__ == "__main__":
    main()
