"""Real loopback HTTP with eight local synthetic owners; no external runtime."""

import os
import threading
import time
from copy import deepcopy
from dataclasses import asdict
from pathlib import Path
from types import SimpleNamespace

import pytest
import test_controller_local_supervision as local_tests
import test_scheduling_transfer as scheduling_tests

from robotactile import controller as controller_module
from robotactile.artifacts import ArtifactStore, StorageBudget, Validation, read_json
from robotactile.controller import BatchController, _persist_status
from robotactile.coordinator import Coordinator, QueueLedger, coordinator_server
from robotactile.protocol import FrozenProtocol, content_hash
from robotactile.publisher import PublishOutcome
from robotactile.results import ConditionResult
from robotactile.supervisor import NodeSupervisor

local_rig = local_tests.rig
source_plans = scheduling_tests.plans


def synthetic_validator(protocol, binding, payload):
    """Pickleable CPU fixture; accepts only this test's explicit synthetic output."""
    assert protocol.document["evidence_tier"] == "synthetic"
    assert (payload / "output" / "fixture.txt").read_text() == binding.sha256
    return Validation((ConditionResult(
        binding.sha256, "Clean", "completed", "success", 1, True, True, True,
    ),))


class SyntheticExecutor(local_tests.Executor):
    def start(self, owner, recipe, *, remaining_runtime_s):
        request = read_json(Path(recipe.argv[recipe.argv.index("--request") + 1]))
        output = Path(request["workspace"]) / "output"
        output.mkdir(parents=True)
        (output / "fixture.txt").write_text(owner.binding_sha256)
        return super().start(owner, recipe, remaining_runtime_s=remaining_runtime_s)


def test_real_http_queue_launches_eight_distinct_lanes_and_backfills_ninth(
    source_plans, tmp_path
):
    plan = deepcopy(source_plans[0])
    protocol = FrozenProtocol.from_dict({
        **plan["contexts"][0]["protocol"], "seeds": list(range(9)),
    })
    plan["contexts"][0]["protocol"] = protocol.document
    plan["groups"] = [{"key": asdict(key), "attempt_id": f"attempt-{key.seed}"}
                      for key in protocol.group_keys()]
    lanes = [{"gpu": index, "gpu_uuid": f"GPU-{index}"} for index in range(8)]
    plan["nodes"]["source"]["lanes"] = lanes
    budget = StorageBudget(64 * 1024**2, 8, 0)
    plan["nodes"]["source"]["storage_budget"] = asdict(budget)
    backend = Coordinator(tmp_path / "coordinator", plan)
    server = coordinator_server(backend, {"source": "x" * 32})
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    ledger = QueueLedger(
        f"http://127.0.0.1:{server.server_port}", "source", token="x" * 32,
        expected_sha256=content_hash(plan), timeout_s=3,
    )
    ledger.enroll({"queue_sha256": content_hash(plan), "sources": []})
    executor = SyntheticExecutor()
    node = NodeSupervisor(tmp_path / "node", "source", executor)
    store = ArtifactStore(
        tmp_path / "artifacts", validator=synthetic_validator,
        validator_sha256="e" * 64, max_files=100, max_bytes=1000, budget=budget,
    )
    control = BatchController(
        protocol=protocol, state_dir=tmp_path / "controller",
        exchange_dir=tmp_path / "exchange", jobs=(),
        nodes={lane["gpu_uuid"]: node for lane in lanes}, store=store, queue_ledger=ledger,
    )
    seen_phases, last = set(), {}

    def poll_until(predicate):
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            ledger.begin_tick()
            try:
                for lane in lanes:
                    result = control.step_gpu(lane["gpu_uuid"])
                    last[lane["gpu_uuid"]] = result
                    seen_phases.add(result.get("phase"))
            finally:
                ledger.end_tick()
            if predicate():
                return
            time.sleep(.005)
        pytest.fail(f"queue state machine stalled: starts={len(executor.starts)}, last={last}")

    try:
        poll_until(lambda: len(executor.starts) == 8)
        assert len({owner.binding_sha256 for owner in executor.starts}) == 8
        assert {owner.gpu_uuid for owner in executor.starts} == {lane["gpu_uuid"] for lane in lanes}
        assert {"rpc_select", "admit", "rpc_claim", "prepare", "rpc_bind", "admit_launch", "launch"} <= seen_phases
        assert len(store.reserved_bindings()) == 8
        first = executor.starts[0]
        executor.finished.add(first.sha256)
        poll_until(lambda: len(executor.starts) == 9)
        assert len({owner.binding_sha256 for owner in executor.starts}) == 9
        assert executor.starts[-1].gpu_uuid == first.gpu_uuid
        poll_until(lambda: first.binding_sha256 not in {
            binding.sha256 for binding in store.reserved_bindings()})
        assert backend.call("source", "completion")["accepted_groups"] == 1
        assert len(backend.call("source", "attempts")) == 9
        assert not executor.stops
        executor.finished.update(owner.sha256 for owner in executor.starts)
        poll_until(lambda: backend.call("source", "completion")["accepted_groups"] == 9)
        poll_until(lambda: not control._inflight and not control._publication_calls
                   and not control._publication_outcomes and not store.reserved_bindings())
        assert len(executor.starts) == len(backend.call("source", "attempts")) == 9
        assert backend.call("source", "completion")["successful"]
    finally:
        control.close()
        server.shutdown()
        server.server_close()
        thread.join(2)
        backend.close()


@pytest.fixture
def http_rig(local_rig, source_plans, tmp_path):
    """Production HTTP serialization; controllable server-side write latency."""
    rig = local_rig
    control = rig.control
    plan = deepcopy(source_plans[0])
    plan["nodes"] = {"node": {**plan["nodes"]["source"], "node_id": "node"}}
    frame = {
        "attempts": [], "allocations": [], "missing": [], "publication_jobs": [],
        "snapshot": {"marker": "fresh"}, "completion": {},
    }
    entered, release = threading.Event(), threading.Event()
    state = SimpleNamespace(slow=None, lost_error_ack=False, writes=[])

    def call(node, method, *args, **kwargs):
        assert node == "node"
        if method == "descriptor":
            return plan
        if method == "node_view":
            return deepcopy(frame)
        if method in frame:
            return deepcopy(frame[method])
        state.writes.append((method, args, kwargs))
        if method == state.slow:
            entered.set()
            assert release.wait(5), "test did not release the HTTP operation"
        if method == "publication_error":
            row = frame["publication_jobs"][0]
            row.update(error=args[1], retry_after=kwargs["retry_after"],
                       failure_count=row["failure_count"] + int(kwargs["count_failure"]),
                       status="blocked" if kwargs["retry_after"] is None else "retry_wait")
            if state.lost_error_ack:
                state.lost_error_ack = False
                raise ConnectionError("test drops HTTP reply after committing error")
        return None

    backend = SimpleNamespace(plan=plan, nodes={"node": {}}, call=call)
    server = coordinator_server(backend, {"node": "x" * 32})
    server.handle_error = lambda *_: None  # The deliberately dropped reply is expected.
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    ledger = QueueLedger(
        f"http://127.0.0.1:{server.server_port}", "node", token="x" * 32,
        expected_sha256=content_hash(plan), timeout_s=3,
    )
    control.queue_ledger = control._ledger = ledger
    control._publication_calls = {}
    control._publication_uncertain = {}
    control._pending_releases = {}
    control._claimed_ready = set()
    control._uncertain_claims = {}
    control._bound_owners = {}
    control._storage_waiting = set()
    control.publisher = SimpleNamespace(poll=lambda: None, available_slots=0)
    control.store = SimpleNamespace(validator_sha256="e" * 64)
    control.state_dir = tmp_path / "status"
    control.state_dir.mkdir()
    try:
        yield SimpleNamespace(**vars(rig), ledger=ledger, frame=frame, entered=entered,
                              release=release, state=state)
    finally:
        release.set()
        ledger.close()
        server.shutdown()
        server.server_close()
        thread.join(2)


@pytest.mark.parametrize("method,phase", [("claim", "rpc_claim"),
                                         ("bind_execution", "rpc_bind")])
def test_slow_http_write_preserves_eight_owners_and_keeps_step_status_responsive(
    http_rig, method, phase
):
    rig = http_rig
    control, ledger = rig.control, rig.ledger
    for index in range(8):
        local_tests.progress(rig, index, 0)
        local_tests.launch(rig, index)
    assert len({owner.binding_sha256 for owner in rig.executor.starts}) == 8
    rig.state.slow = method
    job = rig.jobs[0]
    args = (({**asdict(job), "binding": job.binding},) if method == "claim"
            else (job.binding, rig.owners[0]))
    ledger.begin_tick()
    control._submit_rpc("GPU-0", job, phase, ((method, args, {}),))
    assert rig.entered.wait(1)
    future = control._inflight["GPU-0"][2]
    started = time.monotonic()
    for _ in range(8):
        assert control.step_gpu("GPU-0")["phase"] == phase
        assert control.step_gpu("GPU-1")["state"] == "control_wait"
        _persist_status(control, {"observed_at_unix": 1, "control_transport": ledger.transport_status()})
    assert time.monotonic() - started < .75
    assert control._inflight["GPU-0"][2] is future
    assert sum(row[0] == method for row in rig.state.writes) == 1
    for sequence in range(1, 6):
        rig.clock[0] += 200
        for index in range(8):
            local_tests.progress(rig, index, sequence)
        local_tests.eventually(lambda sequence=sequence: all(
            rig.node._load(owner)["sequence"] == sequence for owner in rig.owners))
    assert len(rig.executor.starts) == 8
    assert not rig.executor.closes and not rig.executor.stops
    assert all(rig.node._load(owner)["runtime_deadline"] == 21700 for owner in rig.owners)
    rig.release.set()
    future.result(timeout=2)
    control.step_gpu("GPU-0")
    assert "GPU-0" not in control._inflight
    ledger.end_tick()


def test_http_publication_error_lost_ack_does_not_count_twice(http_rig):
    rig = http_rig
    control, ledger, binding = rig.control, rig.ledger, rig.jobs[0].binding
    rig.frame["publication_jobs"] = [{
        "binding": binding, "receipt": None, "source": None, "status": "publishing",
        "failure_count": 0, "error": None, "retry_after": None,
    }]
    ledger.call("node_view")
    control._publication_outcomes[binding.sha256] = PublishOutcome(
        binding.sha256, error="transient test error", error_type="ConnectionError",
    )
    rig.state.lost_error_ack = True
    ledger.begin_tick()
    control._publications(ledger, "GPU-0")
    future = control._publication_calls[binding.sha256]["future"]
    local_tests.eventually(future.done)
    with pytest.raises(ConnectionError):
        control._finish_publication_calls()
    assert binding.sha256 in control._publication_outcomes
    assert rig.frame["publication_jobs"][0]["failure_count"] == 1
    ledger.end_tick()
    ledger.call("node_view")
    ledger.begin_tick()
    control._publications(ledger, "GPU-0")
    assert binding.sha256 not in control._publication_outcomes
    assert not control._publication_uncertain
    assert sum(row[0] == "publication_error" for row in rig.state.writes) == 1
    assert rig.frame["publication_jobs"][0]["failure_count"] == 1
    assert not rig.executor.starts
    ledger.end_tick()


def test_close_retains_controller_ownership_while_http_write_is_unresolved(
    http_rig, monkeypatch, tmp_path
):
    rig = http_rig
    control = rig.control
    rig.state.slow = "claim"
    job = rig.jobs[0]
    control._submit_rpc("GPU-0", job, "rpc_claim", ((
        "claim", ({**asdict(job), "binding": job.binding},), {},
    ),))
    assert rig.entered.wait(1)
    fd = os.open(tmp_path / "controller.lock", os.O_RDWR | os.O_CREAT, 0o600)
    control._lock_fd = fd
    original_wait = controller_module.wait
    monkeypatch.setattr(controller_module, "wait", lambda futures, timeout: original_wait(futures, timeout=0))
    try:
        with pytest.raises(RuntimeError, match="ownership retained"):
            control.close()
        assert control._lock_fd == fd and os.fstat(fd)
        assert control._ledger is rig.ledger and not rig.ledger._closed
        assert len(rig.node.snapshot()["executions"]) == 8
        assert not rig.executor.stops
    finally:
        rig.release.set()
        control._inflight["GPU-0"][2].result(timeout=2)
        os.close(fd)
        control._lock_fd = None


@pytest.mark.parametrize("gate", ["quarantine", "backoff"])
def test_select_reply_rechecks_admission_before_reserving(http_rig, monkeypatch, gate):
    rig = http_rig
    job = rig.jobs[0]
    monkeypatch.setattr(rig.ledger, "_request", lambda *_: asdict(job))
    monkeypatch.setattr(rig.node, "admission", lambda _: {"allow_new": gate != "quarantine"})
    if gate == "backoff":
        rig.control._admission_rechecks["GPU-0"] = (time.monotonic() + 10, 1)
    rig.control._submit_rpc("GPU-0", None, "rpc_select", (("next_job", ("GPU-0",), {}),))
    rig.control._inflight["GPU-0"][2].result(timeout=1)
    state = rig.control._finish_rpc("GPU-0", rig.node, True)
    assert state["state"] == ("drained" if gate == "quarantine" else "storage_blocked")
    assert not rig.control._inflight
    assert not rig.executor.starts


@pytest.mark.parametrize("physical_owner", [False, True])
def test_uncertain_claim_capacity_requires_fresh_absence_and_no_owner(
    http_rig, monkeypatch, physical_owner
):
    from robotactile.ledger import LeaseConflict

    rig, released = http_rig, []
    job = rig.jobs[0]

    def request(method, args, kwargs):
        if method == "claim":
            raise ConnectionError("no acknowledgement")
        return deepcopy(rig.frame)

    monkeypatch.setattr(rig.ledger, "_request", request)
    rig.control.store.release = lambda binding, **kw: released.append(binding)
    rig.control._submit_rpc("GPU-0", job, "rpc_claim", (("claim", (job.binding,), {}),))
    local_tests.eventually(rig.control._inflight["GPU-0"][2].done)
    with pytest.raises(ConnectionError):
        rig.control._finish_rpc("GPU-0", rig.node, True)
    assert rig.control._uncertain_claims == {job.binding.sha256: job}
    assert not released
    rig.ledger.call("node_view")  # A fresh authoritative absence, never an old cache.
    monkeypatch.setattr(rig.control, "_publications", lambda *_: None)
    monkeypatch.setattr(rig.control, "_dispatch", lambda *_: {"state": "drained"})
    if physical_owner:
        with pytest.raises(LeaseConflict, match="physical owner"):
            rig.control.step_gpu("GPU-0")
        assert not released
    else:
        monkeypatch.setattr(rig.node, "snapshot", lambda **kw: {"executions": []})
        assert rig.control.step_gpu("GPU-0")["state"] == "drained"
        assert released == [job.binding]
        assert not rig.control._uncertain_claims
