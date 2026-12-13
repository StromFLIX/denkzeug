import multiprocessing
import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from nautionette_backend.backup_admission import (
    BackupAdmission,
    BackupAdmissionClosed,
    BackupDrainTimeout,
    BackupFenceBusy,
    BackupPhase,
    BackupRecoveryRequired,
)


def _wait_phase(gate, phase):
    deadline = time.monotonic() + 2
    while gate.phase() is not phase:
        assert time.monotonic() < deadline
        time.sleep(0.005)


def _run_snapshot(gate, entered, finish):
    with gate.snapshot(drain_timeout_seconds=3):
        entered.set()
        assert finish.wait(3)


@pytest.fixture
def gate(tmp_path):
    admission = BackupAdmission(tmp_path)
    admission.initialize()
    return admission


def test_snapshot_waits_for_existing_work_and_writes_but_admits_no_more(tmp_path, gate):
    work_gate = gate
    coordinator_gate = BackupAdmission(tmp_path)
    entered = threading.Event()
    finish = threading.Event()
    with ThreadPoolExecutor(max_workers=1) as pool:
        try:
            with work_gate.mutation():
                with work_gate.work():
                    snapshot = pool.submit(_run_snapshot, coordinator_gate, entered, finish)
                    _wait_phase(work_gate, BackupPhase.DRAINING)
                    with pytest.raises(BackupAdmissionClosed) as closed, work_gate.work():
                        pytest.fail("Started new work during drain")
                    assert closed.value.phase is BackupPhase.DRAINING
                    with work_gate.mutation():
                        pass  # Existing work may still commit.
                    assert not entered.is_set()
                _wait_phase(work_gate, BackupPhase.READ_ONLY)
                with pytest.raises(BackupAdmissionClosed) as closed, work_gate.mutation():
                    pytest.fail("Admitted a write after closing mutation admission")
                assert closed.value.phase is BackupPhase.READ_ONLY
                assert not entered.is_set()
            assert entered.wait(2)
            with pytest.raises(BackupAdmissionClosed), work_gate.work():
                pytest.fail("Started work during snapshot")
            with pytest.raises(BackupFenceBusy):
                work_gate.recover(reconcile=lambda: None)
            with pytest.raises(BackupFenceBusy), work_gate.snapshot(drain_timeout_seconds=0.1):
                pytest.fail("Started a concurrent snapshot")
        finally:
            finish.set()
        snapshot.result(timeout=2)
    assert work_gate.phase() is BackupPhase.OPEN
    with work_gate.work(), work_gate.mutation():
        pass


@pytest.mark.parametrize("lease", ["work", "mutation"])
def test_drain_timeout_aborts_without_snapshot_and_reopens(gate, lease):
    with getattr(gate, lease)():
        with pytest.raises(BackupDrainTimeout), gate.snapshot(drain_timeout_seconds=0.05):
            pytest.fail("Entered snapshot despite an active lease")
        assert gate.phase() is BackupPhase.OPEN
        with gate.work(), gate.mutation():
            pass


def test_copier_failure_reopens(gate):
    with pytest.raises(OSError, match="disk full"), gate.snapshot(drain_timeout_seconds=1):
        raise OSError("disk full")
    assert gate.phase() is BackupPhase.OPEN


def _crash_while_read_only(path: Path):
    with BackupAdmission(path).snapshot(drain_timeout_seconds=1):
        os._exit(17)


def test_restart_does_not_reopen_a_crashed_snapshot(tmp_path, gate):
    process = multiprocessing.get_context("spawn").Process(target=_crash_while_read_only, args=(tmp_path,))
    try:
        process.start()
        process.join(timeout=5)
        assert process.exitcode == 17
    finally:
        if process.is_alive():
            process.kill()
            process.join()
        process.close()

    restarted = BackupAdmission(tmp_path)
    assert restarted.phase() is BackupPhase.READ_ONLY
    with pytest.raises(BackupRecoveryRequired), restarted.initialize():
        pytest.fail("Reinitialized a live backup control volume")
    with pytest.raises(BackupRecoveryRequired), restarted.snapshot(drain_timeout_seconds=1):
        pytest.fail("Started a snapshot before recovery")
    with pytest.raises(BackupAdmissionClosed), restarted.mutation():
        pytest.fail("Admitted a write before recovery")
    restarted.recover(reconcile=lambda: None)
    with restarted.snapshot(drain_timeout_seconds=1):
        assert gate.phase() is BackupPhase.READ_ONLY
    assert gate.phase() is BackupPhase.OPEN


@pytest.mark.parametrize("phase", [None, "invalid"])
def test_missing_or_invalid_persisted_phase_fails_closed(tmp_path, phase):
    if phase is not None:
        (tmp_path / "phase").write_text(phase, encoding="ascii")
    gate = BackupAdmission(tmp_path)
    with pytest.raises(BackupRecoveryRequired), gate.work():
        pytest.fail("Admitted work with an unknown phase")
    with pytest.raises(BackupRecoveryRequired), gate.mutation():
        pytest.fail("Admitted a write with an unknown phase")
    with pytest.raises(BackupRecoveryRequired):
        gate.recover(reconcile=lambda: None)
