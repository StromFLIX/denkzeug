import hashlib
import importlib.util
import json
from pathlib import Path
from unittest.mock import Mock

import pytest
from nautionette.artcraft import architecture

SOURCE = Path(__file__).resolve().parents[2] / "services/docker-broker-rust/runtime/artcraft_offline.py"
spec = importlib.util.spec_from_file_location("artcraft_offline", SOURCE)
offline = importlib.util.module_from_spec(spec)
spec.loader.exec_module(offline)


@pytest.fixture
def staged(tmp_path):
    target = tmp_path / "artifact"
    target.mkdir()
    (target / ".install.py").write_text("fixed helper")
    (target / ".release.tar.gz").write_bytes(b"archive")
    spec = {
        "app": "cadcraft",
        "version": "1.0.0",
        "arch": architecture(),
        "sha256": hashlib.sha256(b"archive").hexdigest(),
    }
    installer = Mock()
    installer.validate.side_effect = lambda value: value

    def extract(archive, dest, app):
        assert archive.read_bytes() == b"archive"
        assert not list(dest.iterdir())
        (dest / "bin").mkdir()
        (dest / "bin/cadcraft-cli").write_bytes(b"native CLI")

    installer.extract.side_effect = extract
    return spec, target, installer


def test_offline_helper_rechecks_bytes_removes_staging_and_publishes_only_after_probe(staged):
    spec, target, installer = staged
    assert offline.install_offline(spec, target, installer) == spec
    assert json.loads((target / "manifest.json").read_text()) == spec
    assert not list(target.glob(".*"))
    installer.validate.assert_called_once_with(spec)
    installer.probe.assert_called_once_with(target, "cadcraft", spec["version"])


@pytest.mark.parametrize("failure", ["checksum", "size", "symlink", "probe", "nonempty"])
def test_offline_helper_never_publishes_invalid_or_incompatible_artifacts(staged, failure, monkeypatch):
    spec, target, installer = staged
    if failure == "checksum":
        spec["sha256"] = "0" * 64
    elif failure == "size":
        monkeypatch.setattr(offline, "MAX_ARCHIVE", 2)
    elif failure == "symlink":
        (target / ".release.tar.gz").unlink()
        (target / ".release.tar.gz").symlink_to(target / ".install.py")
    elif failure == "nonempty":
        (target / "unexpected").write_bytes(b"not an empty artifact")
    else:
        installer.probe.side_effect = ValueError("unsupported native CLI")
    with pytest.raises(ValueError):
        offline.install_offline(spec, target, installer)
    assert not (target / "manifest.json").exists()
    if failure != "probe":
        installer.extract.assert_not_called()
