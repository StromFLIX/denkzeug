import os
import shutil
import stat
import subprocess  # noqa: S404 -- real age and keygen round-trip
import tarfile

import pytest
from nautionette_backend import backup_archive


@pytest.fixture
def age_keygen(monkeypatch):
    executable = shutil.which("age")
    keygen = shutil.which("age-keygen")
    if not executable or not keygen:
        pytest.skip("age and age-keygen are required for the real archive round-trip")
    monkeypatch.setattr(backup_archive, "_AGE", executable)
    return keygen


def _identity(keygen, path):
    subprocess.run([keygen, "-o", str(path)], check=True, capture_output=True)  # noqa: S603
    return subprocess.check_output([keygen, "-y", str(path)], text=True).strip()  # noqa: S603


def test_encrypted_archive_round_trip(tmp_path, age_keygen):
    snapshot = tmp_path / "snapshot"
    snapshot.mkdir()
    data = snapshot / "data"
    data.write_bytes(b"private backup content")
    os.chmod(data, 0o640)
    (snapshot / "hard").hardlink_to(data)
    (snapshot / "sym").symlink_to("data")
    identity = tmp_path / "private-identity.txt"
    recipient = _identity(age_keygen, identity)
    archive = tmp_path / "backup.tar.gz.age"
    decrypted = tmp_path / "restore.tar.gz"

    backup_archive.package_snapshot(snapshot, archive, recipient=recipient)
    assert archive.read_bytes().startswith(b"age-encryption.org/v1\n")
    assert stat.S_IMODE(archive.stat().st_mode) == 0o600
    assert not decrypted.exists()
    backup_archive.decrypt_archive(archive, decrypted, identity_file=identity)
    assert stat.S_IMODE(decrypted.stat().st_mode) == 0o600
    with tarfile.open(decrypted) as tar:
        assert tar.getmember("./data").mode == 0o640
        assert tar.extractfile("./data").read() == b"private backup content"
        pair = [tar.getmember(f"./{name}") for name in ("data", "hard")]
        (hardlink,) = [member for member in pair if member.islnk()]
        (regular,) = [member for member in pair if member.isfile()]
        assert hardlink.linkname == regular.name
        assert tar.getmember("./sym").linkname == "data"
    assert list(tmp_path.glob(".backup-partial-*")) == []


def test_bad_archive_never_publishes_plaintext_or_replaces_prior_file(tmp_path, age_keygen):
    snapshot = tmp_path / "snapshot"
    snapshot.mkdir()
    (snapshot / "data").write_bytes(b"private backup content")
    identity = tmp_path / "identity"
    recipient = _identity(age_keygen, identity)
    wrong_identity = tmp_path / "wrong-identity"
    _identity(age_keygen, wrong_identity)
    archive = tmp_path / "backup.tar.gz.age"
    restore = tmp_path / "restore.tar.gz"
    backup_archive.package_snapshot(snapshot, archive, recipient=recipient)
    original = archive.read_bytes()
    with pytest.raises(FileExistsError):
        backup_archive.package_snapshot(snapshot, archive, recipient=recipient)
    assert archive.read_bytes() == original

    with pytest.raises(backup_archive.BackupArchiveError):
        backup_archive.decrypt_archive(archive, restore, identity_file=wrong_identity)
    assert not restore.exists()
    archive.write_bytes(original[:-1])
    with pytest.raises(backup_archive.BackupArchiveError):
        backup_archive.decrypt_archive(archive, restore, identity_file=identity)
    assert not restore.exists()
    assert list(tmp_path.glob(".backup-partial-*")) == []


def test_failed_packager_never_publishes_even_if_age_succeeds(tmp_path, age_keygen, monkeypatch):
    snapshot = tmp_path / "snapshot"
    snapshot.mkdir()
    recipient = _identity(age_keygen, tmp_path / "identity")
    destination = tmp_path / "broken.age"
    monkeypatch.setattr(backup_archive, "_TAR", "/usr/bin/false")
    with pytest.raises(backup_archive.BackupArchiveError):
        backup_archive.package_snapshot(snapshot, destination, recipient=recipient)
    assert not destination.exists()
    assert list(tmp_path.glob(".backup-partial-*")) == []


@pytest.mark.parametrize(
    "recipient", ["-o", "age1\nextra", "age1plugin-with-external-process", "ssh-rsa key"]
)
def test_reject_non_native_recipients_without_running_tools(tmp_path, recipient):
    snapshot = tmp_path / "snapshot"
    snapshot.mkdir()
    with pytest.raises(ValueError, match="native age recipient"):
        backup_archive.package_snapshot(snapshot, tmp_path / "backup.age", recipient=recipient)


def test_reject_archive_destination_inside_snapshot(tmp_path):
    with pytest.raises(ValueError, match="inside the snapshot"):
        backup_archive.package_snapshot(tmp_path, tmp_path / "backup.age", recipient="age1test")


def test_archive_space_guard_removes_partial_ciphertext(tmp_path, age_keygen, monkeypatch):
    snapshot = tmp_path / "snapshot"
    snapshot.mkdir()
    (snapshot / "data").write_bytes(os.urandom(2 * 1024**2))
    recipient = _identity(age_keygen, tmp_path / "identity")
    previous = tmp_path / "previous.age"
    previous.write_bytes(b"saved backup")
    destination = tmp_path / "new.age"
    writes = 0

    def check_space(path, *, pending_bytes=0):
        nonlocal writes
        assert path == tmp_path
        if pending_bytes:
            writes += 1
            if writes == 2:
                (partial,) = list(tmp_path.glob(".backup-partial-*"))
                assert partial.stat().st_size > 0
                raise backup_archive.BackupSpaceLow

    monkeypatch.setattr(backup_archive, "check_backup_space", check_space)
    with pytest.raises(backup_archive.BackupSpaceLow, match="1 GiB free"):
        backup_archive.package_snapshot(snapshot, destination, recipient=recipient, guard_space=True)
    assert not destination.exists()
    assert not list(tmp_path.glob(".backup-partial-*"))
    assert previous.read_bytes() == b"saved backup"


def test_archive_never_exposes_a_partial_file_after_writer_error(tmp_path):
    destination = tmp_path / "backup.age"
    with pytest.raises(OSError, match="disk full"), backup_archive._new_private_file(destination) as stream:
        stream.write(b"unfinished")
        raise OSError("disk full")
    assert list(tmp_path.iterdir()) == []
