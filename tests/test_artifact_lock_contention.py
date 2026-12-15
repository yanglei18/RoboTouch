"""Real flock contention must leave release bookkeeping safe to retry."""

from dataclasses import asdict, replace
from pathlib import Path
from threading import Event, Thread

import pytest

from robotactile.artifacts import (
    ArtifactStore,
    StorageBudget,
    Validation,
    read_json,
    write_json,
)
from robotactile.protocol import GroupKey
from robotactile.results import ExecutionBinding


@pytest.fixture
def reserved(tmp_path: Path) -> tuple[ArtifactStore, ExecutionBinding, Path]:
    binding = ExecutionBinding(
        GroupKey("a" * 64, "model", "task", 0), "attempt", "node", 0,
        "/usr/bin/python3", "/output/attempt", "b" * 64, "c" * 64, "d" * 64,
    )
    store = ArtifactStore(
        tmp_path / "artifacts", validator=lambda *_: Validation(()),
        validator_sha256="e" * 64, max_files=10, max_bytes=1024,
        budget=StorageBudget(10 * 1024**2, 2, 0),
    )
    store.reserve(binding, tmp_path)
    return store, binding, store.root / f".reservation-{binding.sha256}.json"


@pytest.mark.parametrize("lock_kind", ["binding", "capacity"])
def test_busy_release_preserves_reservation_and_retries(reserved, lock_kind):
    store, binding, reservation = reserved
    before = reservation.read_bytes()
    name = ".capacity.lock" if lock_kind == "capacity" else ".lock-" + binding.sha256
    errors, done = [], Event()

    def release():
        try:
            store.release(binding, blocking=False)
        except BaseException as error:
            errors.append(error)
        finally:
            done.set()

    thread = Thread(target=release, daemon=True)
    try:
        with store._named_lock(name):
            thread.start()
            assert done.wait(1), "release waited for a busy flock"
            assert len(errors) == 1 and isinstance(errors[0], BlockingIOError)
            assert reservation.read_bytes() == before
            if lock_kind == "capacity":
                # Failure on the second lock must release the first lock too.
                with store._lock(binding, blocking=False):
                    pass
    finally:
        # Release the held lock even on assertion failure, then reap the worker.
        thread.join(timeout=2)
    assert not thread.is_alive()
    store.release(binding, blocking=False)
    assert not reservation.exists()
    store.release(binding, blocking=False)  # Lost acknowledgement is idempotent.


def test_release_rejects_changed_reservation_identity(reserved):
    store, binding, reservation = reserved
    record = read_json(reservation)
    record["binding"] = asdict(replace(binding, attempt_id="other-attempt"))
    write_json(reservation, record, replace=True)
    before = reservation.read_bytes()
    with pytest.raises(ValueError, match="reservation binding mismatch"):
        store.release(binding, blocking=False)
    assert reservation.read_bytes() == before


def test_other_binding_release_cannot_remove_original_reservation(reserved):
    store, binding, reservation = reserved
    before = reservation.read_bytes()
    store.release(replace(binding, attempt_id="other-attempt"), blocking=False)
    assert reservation.read_bytes() == before
    store.release(binding)  # Existing callers retain the default API.
    assert not reservation.exists()


def test_release_retains_failed_stage_and_accounts_its_bytes(reserved):
    store, binding, reservation = reserved
    stage = store.root / ".staging-failed"
    stage.mkdir(mode=0o700)
    payload = stage / "failed-output.txt"
    payload.write_text("preserve failed evidence")
    record = read_json(reservation)
    record["stage"] = stage.name
    write_json(reservation, record, replace=True)
    store.release(binding, blocking=False)
    assert not reservation.exists()
    assert payload.read_text() == "preserve failed evidence"
    entry = read_json(store.root / ".capacity-index.json")["entries"][stage.name]
    assert entry["kind"] == "retained"
    assert entry["bytes"] == payload.stat().st_size


def test_admission_does_not_wait_or_write_when_capacity_lock_is_busy(reserved, tmp_path):
    store, binding, original = reserved
    other = replace(binding, attempt_id="next-attempt")
    pending = store.root / f".reservation-{other.sha256}.json"
    with store._named_lock(".capacity.lock"):
        with pytest.raises(BlockingIOError):
            store.reserve(other, tmp_path, blocking=False)
        assert original.exists() and not pending.exists()
    store.reserve(other, tmp_path, blocking=False)
    assert original.exists() and pending.exists()
