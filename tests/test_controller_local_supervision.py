"""CPU-only local supervision: fake executor, real private temporary node DB."""

import fcntl
import json
import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, replace
from types import SimpleNamespace

import pytest

from robotactile.artifacts import write_json
from robotactile.controller import BatchController, Job, _LocalSupervision
from robotactile.linux_executor import GPUState, Limits, Recipe, UnitState
from robotactile.protocol import GroupKey, content_hash
from robotactile.results import CleanupReceipt, ExecutionBinding
from robotactile.supervisor import AdmissionBlocked, NodeSupervisor


class Executor:
    limits = Limits(21600, 900, 20, 30, 45, 20)

    def __init__(self):
        self.starts = []
        self.closes = []
        self.stops = []
        self.finished = set()

    def boot_id(self):
        return "boot"

    def machine_id(self):
        return "machine"

    def probe(self, uuid):
        return GPUState(True, True)

    def start(self, owner, recipe, *, remaining_runtime_s):
        self.starts.append(owner)
        return self.inspect(owner)

    def inspect(self, owner):
        done = owner.sha256 in self.finished
        return UnitState(owner.sha256, not done, done, done, False, 0 if done else None)

    def request_close(self, owner):
        self.closes.append(owner)

    def stop(self, owner):
        self.stops.append(owner)


def eventually(predicate, timeout=5):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(.005)
    assert predicate(), "local supervision failed to advance within test bound"


@pytest.fixture
def rig(tmp_path):
    clock = [100.0]
    executor = Executor()
    node = NodeSupervisor(tmp_path / "node", "node", executor, clock=lambda: clock[0])
    control = BatchController.__new__(BatchController)
    control.exchange_dir = tmp_path / "exchange"
    control._cleanup_rechecks = {}
    control._admission_rechecks = {}
    control._control_lock = threading.RLock()
    control._inflight = {}
    control._publication_outcomes = {}
    control._io = ThreadPoolExecutor(max_workers=8)
    control._supervision = _LocalSupervision(control._observe, interval=.01)
    control.nodes = {}
    jobs, owners = [], []
    for index in range(8):
        attempt = f"attempt-{index}"
        binding = ExecutionBinding(
            GroupKey("a" * 64, "model", "task", index), attempt, "node", index,
            "/usr/bin/python3", str(control.exchange_dir / "staging" / content_hash(attempt) / "output"),
            "a" * 64, "b" * 64, "c" * 64,
        )
        job = Job(binding, f"GPU-{index}", "fixture:factory", "d" * 64)
        owner = node.prepare(binding, job.gpu_uuid)
        control.nodes[job.gpu_uuid] = node
        control.workspace(job).mkdir(parents=True)
        jobs.append(job)
        owners.append(owner)
    control.jobs = tuple(jobs)
    yield SimpleNamespace(control=control, node=node, executor=executor, clock=clock, jobs=jobs, owners=owners)
    control._supervision.close(timeout=5)
    control._io.shutdown(wait=True)


def progress(rig, index, sequence, *, binding=None):
    job = rig.jobs[index]
    write_json(rig.control.workspace(job) / "progress.json", {
        "schema": "robotactile.worker-progress.v1", "binding_sha256": binding or job.binding.sha256,
        "sequence": sequence, "condition": "Clean", "stage": "actions_committed",
        "observed_monotonic": rig.clock[0],
    }, replace=True)


def launch(rig, index=0):
    rig.control._launch(rig.node, rig.jobs[index], rig.owners[index], Recipe(("/usr/bin/python3",), "/"))


def test_eight_lanes_keep_real_progress_during_blocked_central_rpc(rig):
    """Single serialized control call is stuck, yet >900s local progress survives."""
    control = rig.control
    entered, release = threading.Event(), threading.Event()
    ledger_threads = []

    class Ledger:
        def publication_jobs(self):
            ledger_threads.append(threading.get_ident())
            entered.set()
            assert release.wait(10)
            return []

        def attempts(self):
            ledger_threads.append(threading.get_ident())
            return []

        def record_progress(self, *args):
            ledger_threads.append(threading.get_ident())

    control._ledger = Ledger()
    control.queue_ledger = None
    control.publisher = SimpleNamespace(poll=lambda: None, available_slots=0)
    control._dispatch = lambda *args: {"state": "running"}
    for index in range(8):
        progress(rig, index, 0)
        launch(rig, index)
        owner, job = rig.owners[index], rig.jobs[index]
        control._submit(job.gpu_uuid, job, "observe", control._observe, rig.node, job, owner, {})
    errors = []

    def central():
        try:
            control.step_gpu("GPU-0")
        except BaseException as exc:
            errors.append(exc)

    thread = threading.Thread(target=central)
    thread.start()
    try:
        assert entered.wait(2)
        for sequence in range(1, 7):
            rig.clock[0] += 200
            for index in range(8):
                progress(rig, index, sequence)
            eventually(lambda sequence=sequence: all(
                rig.node._load(owner)["sequence"] == sequence for owner in rig.owners))
        assert rig.clock[0] > 100 + 900
        assert not rig.executor.closes and not rig.executor.stops
        assert all(rig.node._load(owner)["runtime_deadline"] == 21700 for owner in rig.owners)
        assert len(control._supervision._lanes) == len(control._supervision._threads) == 8
        assert thread.is_alive()
        assert set(ledger_threads) == {thread.ident}
    finally:
        release.set()
        thread.join(5)
    assert not errors and not thread.is_alive()
    assert set(ledger_threads) == {thread.ident}


@pytest.mark.parametrize("fresh_late", [False, True])
def test_real_progress_deadline_not_revived(rig, fresh_late):
    rig.node.launch(rig.owners[0], Recipe(("/usr/bin/python3",), "/"))
    rig.clock[0] = 1001
    if fresh_late:
        progress(rig, 0, 10)
    rig.control._supervision.watch(rig.node, rig.jobs[0], rig.owners[0])
    eventually(lambda: bool(rig.executor.closes))
    record = rig.node._load(rig.owners[0])
    assert record["progress_at"] == 100 and record["sequence"] == -1
    assert record["launch_closed"]
    assert rig.executor.closes == [rig.owners[0]]


def test_duplicate_sequence_never_refreshes_budget(rig):
    progress(rig, 0, 1)
    launch(rig)
    eventually(lambda: rig.node._load(rig.owners[0])["sequence"] == 1)
    rig.clock[0] = 500
    progress(rig, 0, 1)
    time.sleep(.05)
    assert rig.node._load(rig.owners[0])["progress_at"] == 100
    rig.clock[0] = 1001
    eventually(lambda: bool(rig.executor.closes))


def test_runtime_remains_absolute(rig):
    rig.node.launch(rig.owners[0], Recipe(("/usr/bin/python3",), "/"))
    rig.clock[0] = 21700
    progress(rig, 0, 100)
    rig.control._supervision.watch(rig.node, rig.jobs[0], rig.owners[0])
    eventually(lambda: bool(rig.executor.closes))
    assert rig.node._load(rig.owners[0])["runtime_deadline"] == 21700


def test_original_owner_registration_and_duplicate_watch(rig):
    manager = rig.control._supervision
    with pytest.raises(ValueError, match="original job/owner"):
        manager.watch(rig.node, rig.jobs[1], rig.owners[0])
    progress(rig, 0, 1)
    launch(rig)
    for _ in range(20):
        manager.watch(rig.node, rig.jobs[0], rig.owners[0])
    eventually(lambda: rig.node._load(rig.owners[0])["sequence"] == 1)
    assert len(manager._threads) == 1
    with pytest.raises(AdmissionBlocked, match="previous local owner"):
        manager.watch(rig.node, rig.jobs[0], replace(rig.owners[0], generation=2))
    assert not rig.executor.closes


def test_foreign_progress_never_updates_original_owner(rig):
    progress(rig, 0, 1, binding=rig.jobs[1].binding.sha256)
    launch(rig)
    eventually(lambda: bool(rig.executor.closes))
    assert rig.executor.closes == [rig.owners[0]]
    assert rig.node._load(rig.owners[0])["sequence"] == -1


def test_watch_does_not_launch_prepared_owner(rig):
    rig.control._supervision.watch(rig.node, rig.jobs[0], rig.owners[0])
    rig.clock[0] = 2000
    time.sleep(.05)
    assert not rig.executor.starts and not rig.executor.closes
    assert not rig.node._load(rig.owners[0])["launch_requested"]
    launch(rig)
    progress(rig, 0, 1)
    eventually(lambda: rig.node._load(rig.owners[0])["sequence"] == 1)
    assert rig.node._load(rig.owners[0])["progress_at"] == 2000


def test_terminal_receipt_and_progress_retained_without_consumption(rig):
    progress(rig, 0, 1)
    launch(rig)
    eventually(lambda: rig.node._load(rig.owners[0])["sequence"] == 1)
    rig.executor.finished.add(rig.owners[0].sha256)
    manager = rig.control._supervision
    eventually(lambda: manager._lanes["GPU-0"]["terminal"])
    result = manager.sample(rig.node, rig.jobs[0], rig.owners[0]).result(1)
    assert result[0].verified and result[1] == ("Clean", "actions_committed")
    assert manager.sample(rig.node, rig.jobs[0], rig.owners[0]).result(1) == result
    assert not rig.executor.closes


def test_close_quiesces_without_worker_signals(rig):
    progress(rig, 0, 1)
    launch(rig)
    eventually(lambda: rig.node._load(rig.owners[0])["sequence"] == 1)
    manager = rig.control._supervision
    manager.close(timeout=2)
    assert not any(thread.is_alive() for thread in manager._threads)
    rig.clock[0] = 2000
    time.sleep(.03)
    assert not rig.executor.closes and not rig.executor.stops
    with pytest.raises(RuntimeError, match="closed"):
        manager.watch(rig.node, rig.jobs[0], rig.owners[0])


def test_unfinished_close_fails_closed_then_can_join(rig):
    entered, release = threading.Event(), threading.Event()

    def observe(*args):
        entered.set()
        assert release.wait(5)
        return None, None, False

    manager = _LocalSupervision(observe, interval=.01)
    rig.node.launch(rig.owners[0], Recipe(("/usr/bin/python3",), "/"))
    manager.watch(rig.node, rig.jobs[0], rig.owners[0])
    try:
        assert entered.wait(2)
        with pytest.raises(RuntimeError, match="ownership retained"):
            manager.close(timeout=.01)
    finally:
        release.set()
        manager.close(timeout=2)
    assert not rig.executor.closes and not rig.executor.stops


def test_unverified_cleanup_backoff_is_local_not_ledger_driven(rig):
    owner = rig.owners[0]
    receipt = CleanupReceipt(owner, 100, True, True, True, False, True, "busy")
    record = {"launch_closed": True, "receipt": asdict(receipt)}
    calls = []
    node = SimpleNamespace(tick=lambda owner, *, recheck: calls.append(recheck) or receipt)
    rig.control._observe(node, rig.jobs[0], owner, record)
    assert calls == [True]
    rig.control._observe(node, rig.jobs[0], owner, record)
    assert calls == [True, False]
    # Main-thread ledger consumption does not extend the background timer.
    original = dict(rig.control._cleanup_rechecks)
    ledger = SimpleNamespace(reconcile=lambda *args: None)
    rig.control._record_cleanup(ledger, node, rig.jobs[0], receipt)
    assert rig.control._cleanup_rechecks == original


def test_resume_only_current_campaign_launched_owners(rig):
    recipe = Recipe(("/usr/bin/python3",), "/")
    rig.node.launch(rig.owners[0], recipe)
    rig.node.launch(rig.owners[1], recipe)
    rig.control.jobs = tuple(job for job in rig.jobs if job != rig.jobs[1])
    progress(rig, 0, 1)
    rig.control._resume_local_supervision()
    eventually(lambda: rig.node._load(rig.owners[0])["sequence"] == 1)
    assert set(rig.control._supervision._lanes) == {"GPU-0"}
    assert len(rig.executor.starts) == 2  # No new launch during bootstrap.


@pytest.mark.parametrize("last_progress", [None, ("Clean", "actions_committed")])
def test_error_mailbox_does_not_drop_later_terminal_receipt(rig, last_progress):
    owner = rig.owners[0]
    rig.node.launch(owner, Recipe(("/usr/bin/python3",), "/"))
    receipt = CleanupReceipt(owner, 100, True, True, True, True, True, "")
    calls = [0]

    def observe(*args):
        calls[0] += 1
        if calls[0] == 1:
            raise OSError("local read temporarily failed")
        return receipt, last_progress, True

    manager = _LocalSupervision(observe, interval=.01)
    try:
        manager.watch(rig.node, rig.jobs[0], owner)
        eventually(lambda: manager._lanes["GPU-0"]["terminal"])
        assert manager.sample(rig.node, rig.jobs[0], owner).result(1)[0] == receipt
        time.sleep(.03)
        assert calls[0] == 2  # Verified closure is not polled repeatedly.
    finally:
        manager.close(timeout=2)


def test_unknown_launch_stays_closed_without_duplicate_start(rig, monkeypatch):
    def failed_start(owner, recipe, **kwargs):
        rig.executor.starts.append(owner)
        raise TimeoutError("launch acknowledgement lost")

    monkeypatch.setattr(rig.executor, "start", failed_start)
    launch(rig)
    eventually(lambda: rig.node._load(rig.owners[0])["launch_closed"])
    launch(rig)
    assert rig.executor.starts == [rig.owners[0]]
    assert rig.node._load(rig.owners[0])["stage"] == "launching"


def test_supplied_progress_record_requires_original_owner(rig):
    rig.node.launch(rig.owners[0], Recipe(("/usr/bin/python3",), "/"))
    progress(rig, 0, 1)
    record = next(row for row in rig.node.snapshot()["executions"]
                  if row["owner"] == asdict(rig.owners[1]))
    with pytest.raises(ValueError, match="original owner/binding"):
        rig.control._worker_progress(rig.node, rig.jobs[0], rig.owners[0], record=record)
    assert rig.node._load(rig.owners[0])["sequence"] == -1
    assert rig.control._worker_progress(rig.node, rig.jobs[0], rig.owners[0]) == ("Clean", "actions_committed")


def test_controller_close_keeps_lock_when_observer_cannot_quiesce(rig, tmp_path):
    control = rig.control
    path = tmp_path / "controller.lock"
    fd = os.open(path, os.O_CREAT | os.O_RDWR, 0o600)
    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    control._lock_fd = fd
    original = control._supervision
    closed = []

    def busy():
        raise RuntimeError("local supervision did not stop; controller ownership retained")

    control._supervision = SimpleNamespace(close=busy)
    control._ledger = SimpleNamespace(close=lambda: closed.append("ledger"))
    try:
        with pytest.raises(RuntimeError, match="ownership retained"):
            control.close()
        assert control._lock_fd == fd and not closed
        other = os.open(path, os.O_RDWR)
        try:
            with pytest.raises(BlockingIOError):
                fcntl.flock(other, fcntl.LOCK_EX | fcntl.LOCK_NB)
        finally:
            os.close(other)
    finally:
        control._supervision = original
        control._lock_fd = None
        os.close(fd)


def test_controller_close_stops_local_threads_before_releasing_lock(rig, tmp_path):
    control = rig.control
    path = tmp_path / "controller.lock"
    control._lock_fd = os.open(path, os.O_CREAT | os.O_RDWR, 0o600)
    fcntl.flock(control._lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    control._admission_io = ThreadPoolExecutor(max_workers=1)
    control._last_status = None
    closed = []

    def close_ledger():
        assert not any(thread.is_alive() for thread in control._supervision._threads)
        closed.append("ledger")

    control._ledger = SimpleNamespace(close=close_ledger)
    control.publisher = SimpleNamespace(close=lambda: closed.append("publisher"))
    launch(rig)
    control.close()
    assert closed == ["publisher", "ledger"] and control._lock_fd is None
    assert not rig.executor.closes and not rig.executor.stops
    other = os.open(path, os.O_RDWR)
    try:
        fcntl.flock(other, fcntl.LOCK_EX | fcntl.LOCK_NB)
    finally:
        os.close(other)


@pytest.mark.parametrize("field,value", [
    ("sequence", None), ("sequence", "1"), ("sequence", True),
    ("condition", None), ("condition", []), ("stage", None), ("stage", 3),
    ("observed_monotonic", None), ("observed_monotonic", "100"),
    ("resource_close_sequence", "1"),
])
def test_malformed_progress_closes_without_skipping_cleanup_tick(rig, field, value):
    progress(rig, 0, 1)
    path = rig.control.workspace(rig.jobs[0]) / "progress.json"
    document = json.loads(path.read_text())
    if value is None:
        del document[field]
    else:
        document[field] = value
    write_json(path, document, replace=True)
    launch(rig)
    eventually(lambda: bool(rig.executor.closes))
    record = rig.node._load(rig.owners[0])
    assert record["sequence"] == -1 and record["runtime_deadline"] == 21700
    assert record["reason"].startswith("worker_progress_invalid:")
    assert record["supervision_health"]["observation_error"] == "ValueError"
    rig.clock[0] = 151
    eventually(lambda: bool(rig.node._load(rig.owners[0])["receipt"]))
    assert rig.executor.stops == [rig.owners[0]]
    assert not rig.node._load(rig.owners[0])["receipt"]["unit_stopped"]


def test_progress_io_failure_still_ticks_deadline_and_retains_health(rig, monkeypatch):
    def unavailable(*args, **kwargs):
        raise OSError("temporary read unavailable")

    monkeypatch.setattr("robotactile.controller.read_json", unavailable)
    launch(rig)
    eventually(lambda: rig.control._supervision.snapshot()["GPU-0"]["observation_error"] == "OSError")
    assert not rig.executor.closes
    rig.clock[0] = 1001
    eventually(lambda: bool(rig.executor.closes))
    record = rig.node._load(rig.owners[0])
    assert record["reason"] == "progress_deadline"
    assert record["supervision_health"]["observation_error"] == "OSError"
    assert record["progress_at"] == 100 and record["runtime_deadline"] == 21700


def test_exact_record_read_failure_does_not_suppress_tick(rig, monkeypatch):
    def unavailable(*args, **kwargs):
        raise OSError("temporary node read unavailable")

    monkeypatch.setattr(rig.node, "execution", unavailable)
    rig.node.launch(rig.owners[0], Recipe(("/usr/bin/python3",), "/"))
    rig.clock[0] = 1001
    rig.control._supervision.watch(rig.node, rig.jobs[0], rig.owners[0])
    eventually(lambda: bool(rig.executor.closes))
    assert rig.node._load(rig.owners[0])["reason"] == "progress_deadline"


def test_temporary_read_recovers_without_rebasing_runtime(rig, monkeypatch):
    from robotactile import controller

    original_read = controller.read_json
    unavailable = threading.Event()
    unavailable.set()

    def read(*args, **kwargs):
        if unavailable.is_set():
            raise PermissionError("temporary file access failure")
        return original_read(*args, **kwargs)

    monkeypatch.setattr(controller, "read_json", read)
    progress(rig, 0, 1)
    launch(rig)
    eventually(lambda: rig.control._supervision.snapshot()["GPU-0"]["observation_error"] == "PermissionError")
    assert not rig.executor.closes
    rig.clock[0] = 200
    progress(rig, 0, 2)
    unavailable.clear()
    eventually(lambda: rig.node._load(rig.owners[0])["sequence"] == 2)
    eventually(lambda: rig.control._supervision.snapshot()["GPU-0"]["last_success_monotonic"] is not None)
    health = rig.control._supervision.snapshot()["GPU-0"]
    assert health["last_error_class"] == "PermissionError"
    assert health["last_success_monotonic"] is not None
    assert rig.node._load(rig.owners[0])["runtime_deadline"] == 21700
    assert rig.node._load(rig.owners[0])["progress_at"] == 200


def test_exact_record_failure_never_expires_unlaunched_owner(rig, monkeypatch):
    def unavailable(*args, **kwargs):
        raise OSError("temporary node read unavailable")

    monkeypatch.setattr(rig.node, "execution", unavailable)
    rig.clock[0] = 30000
    rig.control._supervision.watch(rig.node, rig.jobs[0], rig.owners[0])
    eventually(lambda: rig.control._supervision.snapshot()["GPU-0"]["observation_error"] == "OSError")
    assert rig.node._load(rig.owners[0])["receipt"] is None
    assert not rig.executor.closes and not rig.executor.stops


def test_exact_owner_read_and_compact_snapshot_ignore_long_history(rig, monkeypatch):
    with rig.node._db() as db:
        db.executemany("INSERT INTO executions VALUES (?,?,?)", [
            (f"historical-{i}", "{}", "not decoded by compact readers") for i in range(2000)
        ])
    record = rig.node.execution(rig.owners[0], rig.jobs[0].binding)
    assert record["owner"] == asdict(rig.owners[0])
    assert len(rig.node.snapshot(active_only=True)["executions"]) == 8
    assert len(rig.node.snapshot(bindings=(rig.jobs[0].binding.sha256,))["executions"]) == 1
    assert len(rig.node.snapshot(active_only=True, bindings=())["executions"]) == 8
    with pytest.raises(ValueError):
        rig.node.snapshot()  # The default remains the complete history API.
    with pytest.raises(AdmissionBlocked):
        rig.node.execution(replace(rig.owners[0], generation=2))
    with pytest.raises(AdmissionBlocked):
        rig.node.execution(rig.owners[0], rig.jobs[1].binding)

    def forbidden(*args, **kwargs):
        raise AssertionError("local lane must not scan full history")

    monkeypatch.setattr(rig.node, "snapshot", forbidden)
    progress(rig, 0, 3)
    launch(rig)
    eventually(lambda: rig.node._load(rig.owners[0])["sequence"] == 3)
    eventually(lambda: rig.control._supervision.snapshot()["GPU-0"]["last_success_monotonic"] is not None)
    health = rig.control._supervision.snapshot()["GPU-0"]
    assert health["last_worker_sequence"] == health["consumed_sequence"] == 3
    assert health["runtime_deadline"] == 21700 and health["progress_deadline"] == 1000
    assert health["last_success_monotonic"] is not None


def test_compact_campaign_snapshot_unions_current_and_requested_history(rig):
    record = rig.node._load(rig.owners[0])
    historical = []
    with rig.node._db() as db:
        for index in range(100):
            binding = replace(rig.jobs[0].binding, attempt_id=f"old-{index}")
            owner = replace(rig.owners[0], binding_sha256=binding.sha256)
            historical.append(binding.sha256)
            db.execute("INSERT INTO executions VALUES (?,?,?)", (
                binding.sha256, json.dumps(asdict(owner)),
                json.dumps({**record, "binding": asdict(binding)}),
            ))
    assert len(rig.node.snapshot()["executions"]) == 108
    compact = rig.node.snapshot(active_only=True, bindings=(historical[0],))
    selected = {row["owner"]["binding_sha256"] for row in compact["executions"]}
    assert selected == {owner.binding_sha256 for owner in rig.owners} | {historical[0]}
    assert len(rig.node.snapshot(bindings=())["executions"]) == 0


def test_replaced_verified_owner_stops_observer_without_touching_replacement(rig, monkeypatch):
    owner = rig.owners[0]
    rig.node.launch(owner, Recipe(("/usr/bin/python3",), "/"))
    rig.executor.finished.add(owner.sha256)
    receipt = rig.node.tick(owner)
    assert receipt.verified
    replacement = replace(rig.jobs[0].binding, attempt_id="replacement")
    new_owner = rig.node.prepare(replacement, "GPU-0")
    assert new_owner.generation > owner.generation

    def forbidden(*args, **kwargs):
        raise AssertionError("retired verified owner must not inspect any process")

    monkeypatch.setattr(rig.executor, "inspect", forbidden)
    rig.control._supervision.watch(rig.node, rig.jobs[0], owner)
    eventually(lambda: rig.control._supervision._lanes["GPU-0"]["terminal"])
    assert rig.control._supervision.sample(rig.node, rig.jobs[0], owner).result(1)[0] == receipt
    assert rig.node.execution(new_owner, replacement)["launch_requested"] is False
    assert not rig.executor.closes and not rig.executor.stops
