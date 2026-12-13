"""Host-only capture controller. Exposes fixed backup verbs over a private Unix socket."""

from __future__ import annotations

import argparse
import fcntl
import json
import logging
import os
import shutil
import socket
import socketserver
import stat
import struct
import time
from pathlib import Path

from nautionette_backend.backup_archive import package_snapshot

from scripts import backup_restore
from scripts.backup_live_host import HostCapture

APP_UID = 10001
MAX_REQUEST = 2048
LOG = logging.getLogger(__name__)


def provision(control: Path) -> None:
    backup_restore.private(control.parent)
    if not os.path.lexists(control):
        control.mkdir(mode=0o700)
        with (control / "phase").open("xb") as stream:
            stream.write(b"open")
            stream.flush()
            os.fsync(stream.fileno())
        os.chown(control / "phase", APP_UID, APP_UID)
        os.chown(control, APP_UID, APP_UID)
        from scripts.backup_host import sync_directory

        sync_directory(control)
        sync_directory(control.parent)
    info = control.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != APP_UID or stat.S_IMODE(info.st_mode) != 0o700:
        raise RuntimeError("Invalid private backend control directory")


def bounded_file(path: Path, maximum: int) -> bytes:
    fd = os.open(path, os.O_RDONLY | os.O_CLOEXEC | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as file:
        if not stat.S_ISREG(os.fstat(file.fileno()).st_mode):
            raise ValueError("Invalid local job state")
        data = file.read(maximum + 1)
        if len(data) > maximum:
            raise ValueError("Invalid local job state")
        return data


class CaptureServer(socketserver.UnixStreamServer):
    def __init__(self, directory: Path, control: Path, host: HostCapture) -> None:
        self.directory = directory
        self.control = control
        self.host = host
        self.snapshots = directory / "snapshots"
        self.snapshots.mkdir(mode=0o700, exist_ok=True)
        backup_restore.private(self.snapshots)
        self.socket_path = directory / "rpc" / "capture.sock"
        self.socket_path.unlink(missing_ok=True)
        super().__init__(str(self.socket_path), Handler)
        os.chown(self.socket_path, 0, APP_UID)
        os.chmod(self.socket_path, 0o660)

    def current(self, job_id: str, *, phase: bytes, status: str | None = None) -> None:
        job = json.loads(bounded_file(self.control / "job.json", 8192))
        if (
            job.get("id") != job_id
            or (status is not None and job.get("status") != status)
            or bounded_file(self.control / "phase", 32) != phase
        ):
            raise ValueError("Unexpected backup phase")

    def prune(self, keep: str | None) -> None:
        # Only called from the single-threaded dispatcher, never during a copy.
        cutoff = time.time() - 86400
        for entry in self.snapshots.iterdir():
            if entry.is_symlink() or entry.stat().st_mtime >= cutoff:
                continue
            if (
                backup_restore.matches(backup_restore.ID, entry.name)
                and entry.name != keep
                and entry.is_dir()
            ):
                shutil.rmtree(entry)
            elif entry.is_file() and (
                entry.name.startswith(".backup-partial-")
                or (entry.suffix == ".age" and backup_restore.matches(backup_restore.ID, entry.stem))
            ):
                entry.unlink()


class Handler(socketserver.StreamRequestHandler):
    server: CaptureServer

    def reply(self, result: dict) -> None:
        self.wfile.write(json.dumps(result).encode() + b"\n")

    def handle(self) -> None:
        self.request.settimeout(15)
        _, uid, _ = struct.unpack(
            "3i", self.request.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize("3i"))
        )
        if uid != APP_UID:
            return
        started_stream = False
        operation: object = None
        try:
            line = self.rfile.readline(MAX_REQUEST + 1)
            if len(line) > MAX_REQUEST or not line.endswith(b"\n"):
                return
            request = json.loads(line)
            if not isinstance(request, dict) or set(request) != {"operation", "job_id", "recipient"}:
                raise ValueError("Invalid backup request")
            operation, job_id, recipient = (request[key] for key in ("operation", "job_id", "recipient"))
            if operation == "inventory" and recipient is None:
                if bounded_file(self.server.control / "phase", 32) == b"open":
                    self.server.prune(job_id if isinstance(job_id, str) else None)
                self.reply(
                    {
                        "ok": True,
                        "datasets": self.server.host.datasets(),
                        "available_bytes": shutil.disk_usage(self.server.snapshots).free,
                        "staging_device": self.server.snapshots.stat().st_dev,
                    }
                )
                return
            if not backup_restore.matches(backup_restore.ID, job_id):
                raise ValueError("Invalid backup identity")
            if operation != "package" and recipient is not None:
                raise ValueError("Unexpected backup recipient")
            root = self.server.snapshots / job_id
            if operation == "capture":
                self.server.current(job_id, phase=b"read-only", status="capturing")
                # Refuse if the coordinator isn't holding the exclusive mutation lease.
                fd = os.open(
                    self.server.control / "mutation.lock", os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
                )
                with os.fdopen(fd, "rb") as lease:
                    if not stat.S_ISREG(os.fstat(lease.fileno()).st_mode):
                        raise ValueError("Invalid mutation lease")
                    try:
                        fcntl.flock(lease, fcntl.LOCK_SH | fcntl.LOCK_NB)
                    except BlockingIOError:
                        pass
                    else:
                        raise ValueError("Capture requires the exclusive mutation lease")
                free = shutil.disk_usage(self.server.snapshots).free
                rows = self.server.host.datasets()
                need = sum(3 * row["bytes"] + 24576 * row["entries"] for row in rows) + 128 * 1024**2
                if free < need:
                    self.reply(
                        {
                            "ok": False,
                            "message": "Not enough private host space to stage and encrypt the backup.",
                        }
                    )
                    return
                self.server.host.capture(job_id, root)
                self.server.current(job_id, phase=b"read-only", status="capturing")
                if not (root / "manifest.json").is_file():
                    raise RuntimeError("Capture did not seal a recovery point")
            elif operation == "release":
                self.server.current(job_id, phase=b"read-only")
                self.server.host.release(job_id)
            elif operation == "discard":
                self.server.current(job_id, phase=b"open")
                if root.exists():
                    shutil.rmtree(root)
                self.server.prune(job_id)
            elif operation == "package" and isinstance(recipient, str):
                self.server.current(job_id, phase=b"open", status="packaging")
                backup_restore.private(root)
                encrypted = self.server.snapshots / f"{job_id}.age"
                try:
                    package_snapshot(root, encrypted, recipient=recipient)
                    with encrypted.open("rb") as stream:
                        started_stream = True
                        self.reply({"ok": True})
                        self.wfile.write(encrypted.stat().st_size.to_bytes(8))
                        shutil.copyfileobj(stream, self.wfile, 1024 * 1024)
                finally:
                    encrypted.unlink(missing_ok=True)
                return
            else:
                raise ValueError("Unknown backup operation")
            self.reply({"ok": True})
        except (BrokenPipeError, ConnectionResetError):
            return
        except Exception as exc:  # noqa: BLE001 -- never forward host paths, service output or submitted values
            if os.environ.get("GITHUB_ACTIONS") == "true":
                # Only fixed diagnostics from the host verifier, never inspect data,
                # tracebacks, or values from a client or from Docker.
                verbs = {"inventory", "capture", "release", "package", "discard"}
                verb = operation if isinstance(operation, str) and operation in verbs else "request"
                detail = str(exc) if isinstance(exc, (backup_restore.Rejected,)) else type(exc).__name__
                print(f"::error title=Disposable backup host ({verb})::{detail}", flush=True)
            LOG.warning(
                "Private backup operation failed; check the capture journal on the Docker host", exc_info=True
            )
            if not started_stream:
                try:
                    self.reply(
                        {
                            "ok": False,
                            "message": "The private capture service could not complete this operation.",
                        }
                    )
                except OSError:
                    pass


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project", required=True)
    parser.add_argument("--environment", required=True, choices=("development",))
    parser.add_argument("--directory", required=True, type=Path)
    args = parser.parse_args()
    if (
        os.geteuid() != 0
        or not args.project.startswith("backupdrill")
        or not backup_restore.matches(backup_restore.PROJECT, args.project)
    ):
        parser.error("Use root on a disposable Docker host and a backupdrill Compose project label")
    os.umask(0o077)
    directory = args.directory
    backup_restore.private(directory)
    with (directory / "server.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        # The backend sees only the bind mounts, not this private parent.
        rpc = directory / "rpc"
        rpc.mkdir(mode=0o750, exist_ok=True)
        os.chown(rpc, 0, APP_UID)
        os.chmod(rpc, 0o750)  # noqa: S103 -- only the app group may traverse the socket directory
        control = directory / "control"
        provision(control)
        download = directory / "download"
        if not download.exists():
            download.mkdir(mode=0o700)
            os.chown(download, APP_UID, APP_UID)
        info = download.lstat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != APP_UID or stat.S_IMODE(info.st_mode) != 0o700:
            raise RuntimeError("Invalid encrypted download directory")
        state = directory / "state"
        state.mkdir(mode=0o700, exist_ok=True)
        host = HostCapture(state, args.project, args.environment, control=control)
        with CaptureServer(directory, control, host) as server:
            server.serve_forever()


if __name__ == "__main__":
    main()
