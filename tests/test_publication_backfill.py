"""Publication acknowledgements free capacity independently of lane order."""

import errno
from collections import deque
from types import SimpleNamespace

import pytest

from robotactile.controller import BatchController, Job
from robotactile.protocol import GroupKey
from robotactile.publisher import PublishOutcome
from robotactile.results import ExecutionBinding


@pytest.fixture
def rig():
    control = BatchController.__new__(BatchController)
    jobs = [Job(ExecutionBinding(
        GroupKey("a" * 64, "model", "task", index), f"attempt-{index}",
        "node", index, "/usr/bin/python3", f"/output/{index}",
        "a" * 64, "b" * 64, "c" * 64,
    ), f"GPU-{index}", "fixture:factory", "d" * 64) for index in range(3)]
    control._job = lambda binding: jobs[binding.gpu]
    pending = {j.binding.sha256: {"binding": j.binding, "receipt": None,
               "source": None, "status": "queued"} for j in jobs[1:]}
    events, outcomes = [], deque()
    control._publication_outcomes = {}
    control._admission_rechecks = {"GPU-0": (999, 30), "GPU-resource": (999, 30)}
    control._storage_waiting = {"GPU-0"}
    control.publisher = SimpleNamespace(
        poll=lambda: outcomes.popleft() if outcomes else None, available_slots=0)
    control.store = SimpleNamespace(release=lambda b, **kw: events.append(("release", b.attempt_id)))
    ledger = SimpleNamespace(publication_jobs=lambda: list(pending.values()),
        attempts=lambda: [{"binding": j.binding, "state": "accepted"} for j in jobs])

    def commit(_, job, receipt, published):
        events.append(("commit", job.binding.attempt_id))
        pending.pop(job.binding.sha256)
        return "accepted"

    control._commit = commit
    for job in jobs[1:]:
        outcomes.append(PublishOutcome(job.binding.sha256,
            published=SimpleNamespace(package_sha256="e" * 64, failure=None)))
    return SimpleNamespace(control=control, ledger=ledger, events=events,
        outcomes=outcomes, pending=pending, jobs=jobs)


def test_idle_lane_drains_other_lanes_before_backfill(rig):
    assert rig.control._publications(rig.ledger, "GPU-0") is None
    assert rig.events == [("commit", "attempt-1"), ("release", "attempt-1"),
                          ("commit", "attempt-2"), ("release", "attempt-2")]
    assert "GPU-0" not in rig.control._admission_rechecks
    assert rig.control._admission_rechecks["GPU-resource"] == (999, 30)
    assert not rig.control._storage_waiting
    rig.control._publications(rig.ledger, "GPU-2")
    assert len(rig.events) == 4  # No duplicate acceptance/release.


def test_finished_result_is_reported_only_for_its_own_lane(rig):
    result = rig.control._publications(rig.ledger, "GPU-1")
    assert result["state"] == "accepted" and result["attempt_id"] == "attempt-1"
    assert not rig.pending


def test_lost_commit_ack_preserves_outcome_until_confirmed(rig):
    original = rig.control._commit

    def lost_ack(*args):
        original(*args)
        raise ConnectionError("ack lost after commit")

    rig.control._commit = lost_ack
    with pytest.raises(ConnectionError):
        rig.control._publications(rig.ledger, "GPU-0")
    assert rig.events == [("commit", "attempt-1")]
    assert "GPU-0" in rig.control._admission_rechecks
    rig.control._commit = original
    rig.control._publications(rig.ledger, "GPU-0")
    assert rig.events == [("commit", "attempt-1"), ("release", "attempt-1"),
                          ("commit", "attempt-2"), ("release", "attempt-2")]


def test_unacknowledged_commit_never_releases_reservation(rig):
    def unavailable(*args):
        raise ConnectionError("central unavailable")

    rig.control._commit = unavailable
    with pytest.raises(ConnectionError):
        rig.control._publications(rig.ledger, "GPU-0")
    assert not rig.events and len(rig.pending) == 2
    assert len(rig.control._publication_outcomes) == 2
    assert "GPU-0" in rig.control._admission_rechecks


def test_incomplete_publication_does_not_free_capacity(rig):
    rig.outcomes.clear()
    rig.control._publications(rig.ledger, "GPU-0")
    assert not rig.events and len(rig.pending) == 2
    assert "GPU-0" in rig.control._admission_rechecks


@pytest.mark.parametrize("ready", [False, True])
def test_normal_poll_never_reads_attempt_history(rig, ready):
    if not ready:
        rig.outcomes.clear()

    def no_history():
        pytest.fail("ordinary publication polling must not scan attempt history")

    rig.ledger.attempts = no_history
    rig.control._publications(rig.ledger, "GPU-0")
    assert len(rig.events) == (4 if ready else 0)


def test_unchanged_outbox_is_read_once_and_reused_for_publisher(rig):
    rig.outcomes.clear()
    reads, started = [], []
    rig.ledger.publication_jobs = lambda: reads.append(True) or list(rig.pending.values())
    rig.control.protocols = {"a" * 64: object()}
    rig.control.publisher.available_slots = 2

    def start(spec):
        started.append(spec.binding.attempt_id)
        rig.control.publisher.available_slots -= 1

    rig.control.publisher.start = start
    rig.control._publications(rig.ledger, "GPU-0")
    assert reads == [True]
    assert started == ["attempt-1", "attempt-2"]
    assert not rig.events  # Starting publication grants no capacity release.


def test_release_failure_retains_outcome_without_duplicate_commit(rig):
    release = rig.control.store.release
    calls = []

    def fail_once(binding, **kwargs):
        calls.append(binding.attempt_id)
        if len(calls) == 1:
            raise OSError("temporary storage failure")
        release(binding)

    rig.control.store.release = fail_once
    with pytest.raises(OSError):
        rig.control._publications(rig.ledger, "GPU-0")
    assert rig.jobs[1].binding.sha256 in rig.control._publication_outcomes
    rig.control._publications(rig.ledger, "GPU-0")
    assert rig.events == [("commit", "attempt-1"), ("release", "attempt-1"),
                          ("commit", "attempt-2"), ("release", "attempt-2")]


def test_busy_capacity_retains_acknowledged_outcome_and_wakes_only_after_release(rig):
    release = rig.control.store.release
    busy = True

    def release_nonblocking(binding, *, blocking):
        assert not blocking
        if busy:
            raise BlockingIOError("capacity lock is busy")
        release(binding)

    rig.control.store.release = release_nonblocking
    rig.control._publications(rig.ledger, "GPU-0")
    assert rig.events == [("commit", "attempt-1"), ("commit", "attempt-2")]
    assert len(rig.control._pending_releases) == len(rig.control._publication_outcomes) == 2
    assert "GPU-0" in rig.control._admission_rechecks
    busy = False
    rig.control._publications(rig.ledger, "GPU-0")
    assert rig.events[-2:] == [("release", "attempt-1"), ("release", "attempt-2")]
    assert not rig.control._pending_releases and not rig.control._publication_outcomes
    assert "GPU-0" not in rig.control._admission_rechecks


@pytest.mark.parametrize("error_type,error_errno,prior_failures,delay,count_failure", [
    ("CapacityBlocked", None, 5, 30, False),
    ("TimeoutError", None, 0, 1, True),
    ("TimeoutError", None, 1, None, True),
    ("OSError", errno.EAGAIN, 0, 1, True),
    ("OSError", errno.EBADF, 0, None, True),
    ("ValueError", None, 0, None, True),
])
def test_publication_recovery_budget_is_unchanged(
    rig, monkeypatch, error_type, error_errno, prior_failures, delay, count_failure
):
    monkeypatch.setattr("robotactile.controller.time.time", lambda: 100.0)
    rig.outcomes.clear()
    binding = rig.jobs[1].binding
    rig.pending[binding.sha256]["failure_count"] = prior_failures
    rig.outcomes.append(PublishOutcome(binding.sha256, error="failure",
                       error_type=error_type, error_errno=error_errno))
    errors = []
    rig.ledger.publication_error = lambda *args, **kwargs: errors.append((args, kwargs))
    rig.control._publications(rig.ledger, "GPU-0")
    assert errors == [((binding, "failure"), {
        "retry_after": 100.0 + delay if delay is not None else None,
        "count_failure": count_failure,
    })]
    assert not rig.events
    assert binding.sha256 not in rig.control._publication_outcomes
