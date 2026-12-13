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
