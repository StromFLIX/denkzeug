"""Private Unix-socket RPC server for the Compose-native `backup` service.

Only accepts peer connections from the backend container UID (10001) or root
(for local healthcheck) over a private Unix socket on the shared `backup-control`
volume. Exposes fixed verbs; never grants generic Docker execution.
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import signal
import socket
import socketserver
import struct
from pathlib import Path
from typing import Any

from scripts import backup_restore as restore
from services.backup.engine import APP_UID, BACKUP_ID, ComposeBackupEngine

LOG = logging.getLogger("denkzeug.backup.server")
MAX_REQUEST = 16 * 1024  # small JSON envelope (secret key + metadata)


class BackupRPCServer(socketserver.ThreadingUnixStreamServer):
    allow_reuse_address = True

    def __init__(self, socket_path: Path, engine: ComposeBackupEngine) -> None:
        self.engine = engine
        self.socket_path = socket_path
        socket_path.parent.mkdir(mode=0o750, parents=True, exist_ok=True)
        os.chown(socket_path.parent, 0, APP_UID)
        os.chmod(socket_path.parent, 0o750)  # noqa: S103 -- group=APP_UID private RPC directory
        socket_path.unlink(missing_ok=True)
        super().__init__(str(socket_path), RequestHandler)
        os.chown(socket_path, 0, APP_UID)
        os.chmod(socket_path, 0o660)


class RequestHandler(socketserver.StreamRequestHandler):
    server: BackupRPCServer

    def _reply(self, payload: dict[str, Any]) -> None:
        self.wfile.write(json.dumps(payload).encode("utf-8") + b"\n")
        self.wfile.flush()

    def _resolve_archive(self, req: dict[str, Any]) -> tuple[Path, bool]:
        archive_id = req.get("archive_id")
        upload_name = req.get("upload_name")
        if archive_id and upload_name:
            raise restore.Rejected("Specify either archive_id or upload_name, not both")
        if archive_id:
            if not isinstance(archive_id, str) or not BACKUP_ID.fullmatch(archive_id):
                raise restore.Rejected("Invalid archive ID")
            path = (self.server.engine.archives_dir / f"denkzeug-{archive_id}.tar.gz.age").resolve()
            if path.parent != self.server.engine.archives_dir.resolve():
                raise restore.Rejected("Invalid archive path")
            return path, False
        if upload_name:
            if (
                not isinstance(upload_name, str)
                or "/" in upload_name
                or "\\" in upload_name
                or not upload_name.startswith(".restore-upload-")
                or not upload_name.endswith(".tar.gz.age")
            ):
                raise restore.Rejected("Invalid uploaded restore file")
            path = (self.server.engine.archives_dir / upload_name).resolve()
            if path.parent != self.server.engine.archives_dir.resolve():
                raise restore.Rejected("Invalid uploaded restore path")
            return path, True
        raise restore.Rejected("Missing archive reference")

    def handle(self) -> None:
        self.request.settimeout(30)
        _, uid, _ = struct.unpack(
            "3i", self.request.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize("3i"))
        )
        if uid not in {APP_UID, 0}:
            return

        started_stream = False
        operation = "unknown"
        try:
            raw = self.rfile.readline(MAX_REQUEST + 1)
            if not raw or not raw.endswith(b"\n") or len(raw) > MAX_REQUEST:
                raise restore.Rejected("Invalid capture request")
            req = json.loads(raw)
            if not isinstance(req, dict):
                raise restore.Rejected("Invalid capture request")
            operation = str(req.get("operation") or "")
            job_id = req.get("job_id")
            recipient = req.get("recipient")
            engine = self.server.engine

            if operation == "ping":
                self._reply({"ok": True, "status": "ok"})
                return

            if operation == "inventory":
                info = engine.inventory()
                self._reply({"ok": True, **info})
                return

            if operation == "capture":
                if not isinstance(job_id, str):
                    raise restore.Rejected("Missing backup job ID")
                self.request.settimeout(10800)
                engine.capture(job_id)
                self._reply({"ok": True})
                return

            if operation == "release":
                self.request.settimeout(600)
                engine.release()
                self._reply({"ok": True})
                return

            if operation == "package":
                if not isinstance(job_id, str) or not isinstance(recipient, str):
                    raise restore.Rejected("Missing job ID or recipient")
                self.request.settimeout(10800)
                if req.get("direct"):
                    reply = engine.package_direct(job_id, recipient)
                    self._reply(reply)
                    return
                started_stream = True
                engine.package_to_stream(job_id, recipient, self.wfile)
                return

            if operation == "discard":
                if isinstance(job_id, str):
                    engine.discard(job_id)
                self._reply({"ok": True})
                return

            if operation == "verify_restore":
                secret_key = req.get("secret_key")
                if not isinstance(secret_key, str) or not secret_key.strip():
                    raise restore.Rejected("Enter your recovery key to verify this backup.")
                archive_path, is_upload = self._resolve_archive(req)
                if req.get("async"):
                    status = engine.start_verify_async(
                        archive_path,
                        secret_key,
                        source_upload=archive_path.name if is_upload else None,
                    )
                    self._reply({"ok": True, "restore": status})
                    return
                self.request.settimeout(3600)
                details = engine.verify_archive(archive_path, secret_key)
                self._reply({"ok": True, "restore_preview": details})
                return

            if operation == "start_restore":
                pause_schedules = bool(req.get("pause_schedules", True))
                skip_safety = bool(req.get("skip_safety_snapshot", False))
                verify_token = req.get("verify_token")
                if isinstance(verify_token, str) and verify_token:
                    result = engine.start_restore_from_verified(
                        verify_token,
                        pause_schedules=pause_schedules,
                        skip_safety_snapshot=skip_safety,
                    )
                    self._reply({"ok": True, "restore": result})
                    return
                secret_key = req.get("secret_key")
                if not isinstance(secret_key, str) or not secret_key.strip():
                    raise restore.Rejected("Enter your recovery key to restore this backup.")
                archive_path, is_upload = self._resolve_archive(req)
                self.request.settimeout(3600)
                result = engine.start_restore(
                    archive_path,
                    secret_key,
                    pause_schedules=pause_schedules,
                    cleanup_archive=is_upload,
                    skip_safety_snapshot=skip_safety,
                )
                self._reply({"ok": True, "restore": result})
                return

            if operation == "restore_status":
                self._reply({"ok": True, "restore": engine.restore_status()})
                return

            raise restore.Rejected(f"Unsupported backup operation: {operation}")
        except restore.Rejected as exc:
            if not started_stream:
                self._reply({"ok": False, "message": str(exc)})
        except Exception:  # noqa: BLE001 -- never expose internals across socket
            LOG.exception("Backup RPC %s failed", operation)
            if not started_stream:
                self._reply({"ok": False, "message": "The backup service rejected or failed the operation."})


def _healthcheck(socket_path: Path) -> int:
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as conn:
            conn.settimeout(4)
            conn.connect(str(socket_path))
            conn.sendall(b'{"operation":"ping"}\n')
            line = conn.makefile("rb").readline(4096)
            data = json.loads(line)
            return 0 if data.get("ok") else 1
    except Exception:  # noqa: BLE001
        return 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--base-dir",
        type=Path,
        default=Path(os.environ.get("BACKUP_SERVICE_DIR", "/var/lib/denkzeug-backup")),
    )
    parser.add_argument(
        "--control-dir",
        type=Path,
        default=Path(os.environ.get("BACKUP_CONTROL_DIR", "/var/lib/denkzeug-backup/control")),
    )
    parser.add_argument(
        "--archives-dir",
        type=Path,
        default=Path(os.environ.get("BACKUP_ARCHIVES_DIR", "/var/lib/denkzeug-backup/archives")),
    )
    parser.add_argument(
        "--socket",
        type=Path,
        default=Path(os.environ.get("BACKUP_CAPTURE_SOCKET", "/var/lib/denkzeug-backup/rpc/capture.sock")),
    )
    parser.add_argument("--project", default=os.environ.get("BACKUP_COMPOSE_PROJECT") or None)
    parser.add_argument("--healthcheck", action="store_true")
    args = parser.parse_args(argv)

    if args.healthcheck:
        return _healthcheck(args.socket)

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    engine = ComposeBackupEngine(
        base_dir=args.base_dir,
        control_dir=args.control_dir,
        archives_dir=args.archives_dir,
        project_override=args.project,
    )
    engine.provision_control()
    engine.recover_on_startup()

    server = BackupRPCServer(args.socket, engine)

    def _stop(_signum: int, _frame: Any) -> None:
        raise KeyboardInterrupt

    signal.signal(signal.SIGTERM, _stop)
    signal.signal(signal.SIGINT, _stop)
    LOG.info("Backup service ready on %s", args.socket)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        LOG.info("Backup service shutting down")
    finally:
        server.server_close()
        args.socket.unlink(missing_ok=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
