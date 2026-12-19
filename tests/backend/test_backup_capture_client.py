import json
import socketserver
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path
from threading import Thread

import pytest
from nautionette_backend.backup_capture_client import CaptureClient
from nautionette_backend.backup_storage import BackupStorageError


@contextmanager
def controller(tmp: Path, response: bytes) -> Generator[CaptureClient]:
    path = tmp / "control.sock"

    class Handler(socketserver.StreamRequestHandler):
        def handle(self) -> None:
            request = json.loads(self.rfile.readline())
            assert request["job_id"] == "a" * 32
            assert set(request) == {"job_id", "recipient", "operation"}
            self.wfile.write(response)

    with socketserver.UnixStreamServer(str(path), Handler) as server:
        worker = Thread(target=server.handle_request)
        worker.start()
        try:
            yield CaptureClient(path, "a" * 32)
        finally:
            worker.join(timeout=5)
            assert not worker.is_alive()


def test_ciphertext_transfer_publishes_only_after_its_length_is_verified(tmp_path: Path) -> None:
    path = tmp_path / "result.age"
    payload = b"age ciphertext fixture"
    with controller(tmp_path, b'{"ok":true}\n' + len(payload).to_bytes(8) + payload) as client:
        client.package(path, recipient="public-key")
        assert path.read_bytes() == payload
        assert path.stat().st_mode & 0o777 == 0o600


def test_truncated_transfer_leaves_no_artifact(tmp_path: Path) -> None:
    path = tmp_path / "result.age"
    with controller(tmp_path, b'{"ok":true}\n' + (30).to_bytes(8) + b"incomplete") as client:
        with pytest.raises(BackupStorageError, match="interrupted"):
            client.package(path, recipient="public-key")
    assert not path.exists()
    assert not list(tmp_path.glob(".backup-partial-*"))


@pytest.mark.parametrize("guard_space", [False, True])
def test_http_broker_transport_sends_internal_token_and_maps_routes(
    tmp_path: Path, guard_space: bool
) -> None:
    from http.server import BaseHTTPRequestHandler, HTTPServer

    received: list[tuple[str, str, str | None, dict[str, object] | None]] = []
    archive_path = tmp_path / f"denkzeug-{'a' * 32}.tar.gz.age"

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: object) -> None:
            return

        def _reply(self, payload: dict[str, object], status: int = 200) -> None:
            raw = json.dumps(payload).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self) -> None:
            received.append(("GET", self.path, self.headers.get("X-Internal-Token"), None))
            if self.path == "/backup/status":
                self._reply(
                    {
                        "ok": True,
                        "restore": {"status": "idle"},
                        "progress": {
                            "operation": "capture",
                            "job_id": "a" * 32,
                            "stage": "copying",
                            "detail": "Copying maxio-data (4/8)…",
                            "current": 4,
                            "total": 8,
                            "dataset": "maxio-data",
                            "bytes_done": 1024,
                            "bytes_total": 4096,
                        },
                    }
                )
            elif self.path == "/backup/inventory":
                self._reply(
                    {
                        "ok": True,
                        "datasets": [{"name": "backend-data", "bytes": 128, "entries": 2}],
                        "available_bytes": 10_000_000,
                        "staging_device": 7,
                        "guard_space_supported": True,
                    }
                )

        def do_POST(self) -> None:
            length = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(length)) if length else {}
            received.append(("POST", self.path, self.headers.get("X-Internal-Token"), body))
            if self.path == "/backup/package":
                archive_path.write_bytes(b"encrypted-direct")
                self._reply(
                    {
                        "ok": True,
                        "published_direct": True,
                        "size": len(b"encrypted-direct"),
                        "sha256": "0" * 64,
                    }
                )
            elif self.path == "/backup/restore/verify":
                self._reply({"ok": False, "message": "Wrong recovery key"})
            else:
                self._reply({"ok": True})

    server = HTTPServer(("127.0.0.1", 0), Handler)
    port = server.server_address[1]
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        client = CaptureClient(
            job_id="a" * 32,
            broker_url=f"http://127.0.0.1:{port}",
            internal_token="secret-internal",
            direct_publish=True,
            guard_space=guard_space,
        )
        if guard_space:
            with pytest.raises(BackupStorageError, match="does not support"):
                client.capture()
        assert client.ping() is True
        restore_state, progress = client.status()
        assert restore_state.status == "idle"
        assert progress is not None
        assert progress.dataset == "maxio-data"
        assert progress.bytes_done == 1024
        datasets, avail, dev = client.capacity()
        assert len(datasets) == 1 and avail == 10_000_000 and dev == 7
        client.capture()
        client.release()
        reply = client.package(archive_path, recipient="age1" + "q" * 58)
        assert reply.published_direct is True
        assert archive_path.read_bytes() == b"encrypted-direct"
        with pytest.raises(BackupStorageError, match="Wrong recovery key"):
            client.verify_restore(secret_key="AGE-SECRET-KEY-1" + "Q" * 58, archive_id="a" * 32)
    finally:
        server.shutdown()
        server.server_close()

    assert all(tok == "secret-internal" for _, _, tok, _ in received)
    for _, path, _, body in received:
        if path in {"/backup/capture", "/backup/package"}:
            assert body is not None
            assert body.get("guard_space", False) is guard_space
            assert ("guard_space" in body) is guard_space
    assert [path for _, path, _, _ in received] == [
        "/backup/status",
        "/backup/status",
        "/backup/inventory",
        "/backup/capture",
        "/backup/release",
        "/backup/package",
        "/backup/restore/verify",
    ]
