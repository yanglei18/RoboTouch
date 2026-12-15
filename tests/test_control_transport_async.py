"""Bounded telemetry IO without GPU processes or external transport."""

import gzip
import json
import threading
import time
import urllib.error
import urllib.request
from copy import deepcopy
from types import MethodType, SimpleNamespace

import pytest
import test_scheduling_transfer as scheduling_tests

from robotactile import controller as controller_module
from robotactile import coordinator, fleet
from robotactile.controller import BatchController, _persist_status
from robotactile.controller_status import terminal_ready
from robotactile.coordinator import (
    Coordinator,
    QueueLedger,
    QueueViewPending,
    coordinator_server,
)
from robotactile.ledger import LeaseConflict
from robotactile.protocol import FrozenProtocol, content_hash
from robotactile.retry import QueueRecoveryPolicy

source_plans = scheduling_tests.plans


@pytest.mark.parametrize("explicit", [False, True])
def test_legacy_recovery_policy_resumes_without_rewriting_file(plans, explicit):
    plan, _, root = plans
    policy = QueueRecoveryPolicy(enabled=True)
    value = Coordinator(root, plan, recovery_policy=policy)
    value.close()
    path = root / "recovery_config.json"
    legacy = json.loads(path.read_text())
    legacy["policy"].pop("allow_authorized_operator_interruptions")
    original = (json.dumps(legacy, indent=3) + "\n").encode()
    path.write_bytes(original)
    kwargs = {"recovery_policy": policy} if explicit else {}
    value = Coordinator(root, plan, **kwargs)
    try:
        assert not value.recovery_policy.allow_authorized_operator_interruptions
        assert path.read_bytes() == original
        assert not (root / "recovery_config_history").exists()
    finally:
        value.close()


def test_legacy_recovery_false_cannot_be_upgraded_to_true(plans):
    plan, _, root = plans
    value = Coordinator(root, plan, recovery_policy=QueueRecoveryPolicy(enabled=True))
    value.close()
    path = root / "recovery_config.json"
    legacy = json.loads(path.read_text())
    legacy["policy"].pop("allow_authorized_operator_interruptions")
    original = json.dumps(legacy).encode()
    path.write_bytes(original)
    with pytest.raises(ValueError, match="configuration is immutable"):
        Coordinator(root, plan, recovery_policy=QueueRecoveryPolicy(
            enabled=True, allow_authorized_operator_interruptions=True,
        ))
    assert path.read_bytes() == original


@pytest.fixture
def plans(request):
    return request.getfixturevalue("source_plans")


@pytest.fixture
def queue(plans, monkeypatch):
    plan, _, _ = plans
    frame = {
        "attempts": [], "allocations": [], "missing": [], "publication_jobs": [],
        "snapshot": {"marker": "original"}, "completion": {},
    }

    def request(self, method, args, kwargs):
        if method == "descriptor":
            return plan
        if method == "node_view":
            return deepcopy(frame)
        return None

    monkeypatch.setattr(QueueLedger, "_request", request)
    value = QueueLedger("http://127.0.0.1:1", "source", expected_sha256=content_hash(plan), timeout_s=0.1)
    yield value, frame
    value.close()


def test_slow_report_does_not_block_local_status_or_coalesce_unboundedly(queue, monkeypatch, tmp_path):
    ledger, frame = queue
    started, release, last_sent = threading.Event(), threading.Event(), threading.Event()
    sent = []

    def request(method, args, kwargs):
        if method == "node_view":
            return deepcopy(frame)
        snapshot = args[0]
        if not sent:
            started.set()
            assert release.wait(2)
        sent.append(snapshot)
        if snapshot["observed_at_unix"] == 100:
            last_sent.set()

    monkeypatch.setattr(ledger, "_request", request)
    controller = SimpleNamespace(state_dir=tmp_path, queue_ledger=ledger)
    original = {"observed_at_unix": 1, "controller": {"state": "running"}}
    try:
        _persist_status(controller, original)
        assert started.wait(1)
        original["controller"]["state"] = "mutated"
        for tick in range(2, 101):
            _persist_status(controller, {"observed_at_unix": tick})
        ledger.begin_tick()
        assert ledger.connected()
        assert json.loads((tmp_path / "status.json").read_text())["observed_at_unix"] == 100
        assert ledger._report_latest == {"observed_at_unix": 100}
        assert sent == []
    finally:
        release.set()
    assert last_sent.wait(1)
    assert [row["observed_at_unix"] for row in sent] == [1, 100]
    assert sent[0]["controller"]["state"] == "running"


def test_blocked_prefetch_keeps_loop_responsive_and_expires_old_frame(queue, monkeypatch):
    ledger, frame = queue
    started, release = threading.Event(), threading.Event()

    def request(*args):
        started.set()
        assert release.wait(2)
        return deepcopy(frame)

    monkeypatch.setattr(ledger, "_request", request)
    try:
        ledger.begin_tick()
        assert started.wait(1)
        ledger.begin_tick()
        assert ledger.connected()
        assert not ledger._read_future.done()
        ledger._frame_at = time.monotonic() - 31
        ledger.begin_tick()
        assert not ledger.connected()
    finally:
        release.set()
    ledger._read_future.result(timeout=1)


def test_old_prefetch_cannot_overwrite_write_or_restore_lost_ack(queue, monkeypatch):
    ledger, frame = queue
    started, release = threading.Event(), threading.Event()
    writes = []

    def request(method, args, kwargs):
        if method == "claim":
            writes.append(args)
            raise ConnectionError("acknowledgement lost")
        started.set()
        assert release.wait(2)
        return deepcopy(frame)

    monkeypatch.setattr(ledger, "_request", request)
    try:
        ledger.begin_tick()
        assert started.wait(1)
        with pytest.raises(ConnectionError):
            ledger.call("claim", "binding")
        assert ledger._cache_dirty and not ledger.available
    finally:
        release.set()
    ledger._read_future.result(timeout=1)
    # Prevent another background submission while checking the discarded reply.
    ledger._read_retry_at = float("inf")
    ledger.begin_tick()
    assert ledger._cache_dirty and not ledger.available
    assert writes == [("binding",)]
    fresh = {**frame, "snapshot": {"marker": "committed"}}
    control_thread = threading.get_ident()

    def recovered_request(*args):
        assert threading.get_ident() != control_thread
        return fresh

    monkeypatch.setattr(ledger, "_request", recovered_request)
    with pytest.raises(QueueViewPending):
        ledger.snapshot()
    assert ledger._cache_dirty and not ledger.available
    ledger._read_retry_at = 0
    ledger.begin_tick()
    ledger._read_future.result(timeout=1)
    ledger.begin_tick()
    assert ledger.snapshot() == {"marker": "committed"}
    assert not ledger._cache_dirty


def test_failed_prefetch_pauses_new_claims_and_backs_off(queue, monkeypatch):
    ledger, _ = queue
    calls = []

    def request(*args):
        calls.append(args)
        raise ConnectionError("read unavailable")

    monkeypatch.setattr(ledger, "_request", request)
    ledger.begin_tick()
    with pytest.raises(ConnectionError):
        ledger._read_future.result(timeout=1)
    ledger.begin_tick()
    assert not ledger.connected()
    assert ledger._read_future is None
    assert ledger._read_retry_at > time.monotonic()
    ledger.begin_tick()
    assert len(calls) == 1


@pytest.mark.parametrize("prior_status", [True, False])
def test_dirty_snapshot_outage_keeps_same_controller_until_fresh_recovery(
    queue, monkeypatch, tmp_path, prior_status
):
    ledger, frame = queue
    tick = [0]
    clock = [100.0]
    writes, offline, statuses, finalized, notifications, completion_checks = [], [], [], [], [], []
    lost_ack_tick = 2 if prior_status else 1
    recovered_tick = lost_ack_tick + 2
    original_owner = object()
    node = SimpleNamespace(owner=original_owner)
    monkeypatch.setattr(controller_module.time, "monotonic", lambda: clock[0])

    def request(method, args, kwargs):
        if method == "claim":
            writes.append(args)
            raise ConnectionError("write committed but acknowledgement lost")
        assert method == "node_view"
        if tick[0] < recovered_tick:
            raise ConnectionError("snapshot refresh unavailable")
        return {**deepcopy(frame), "snapshot": {"marker": "fresh"}}

    original_begin_tick = ledger.begin_tick

    def begin_tick():
        tick[0] += 1
        assert tick[0] <= recovered_tick, "controller must resume from fresh frame"
        clock[0] += 2
        original_begin_tick()

    def prefetch():
        # Model a completed asynchronous read at a deterministic loop boundary.
        # Dirty getters may also poll completion; polling must not advance time
        # or deliver an unavailable frame early.
        if tick[0] == recovered_tick:
            ledger._remember("node_view", (), {}, {
                **deepcopy(frame), "snapshot": {"marker": "fresh"},
            })
            ledger.available = True

    monkeypatch.setattr(ledger, "_request", request)
    monkeypatch.setattr(ledger, "_prefetch_view", prefetch)
    monkeypatch.setattr(ledger, "begin_tick", begin_tick)
    controller = SimpleNamespace(
        queue_ledger=ledger, _ledger=ledger, _control_lock=threading.RLock(),
        nodes={"gpu": node}, state_dir=tmp_path, _inflight={},
        _pending_releases={}, _remote_queue=True, _uncertain_claims={},
    )
    controller._step_gpu = MethodType(BatchController._step_gpu, controller)
    controller._finish_publication_calls = MethodType(
        BatchController._finish_publication_calls, controller
    )

    def offline_step(current_node, gpu_uuid):
        assert current_node.owner is original_owner
        assert ledger._cache_dirty and not ledger.available
        offline.append((tick[0], gpu_uuid))
        return {"state": "coordinator_unavailable", "new_claims_paused": True}

    controller._offline_step = offline_step

    def step(gpu_uuid, **kwargs):
        if not ledger.connected():
            # Exercise the production gate into offline supervision, before
            # any claim/admission/launch code can execute.
            return BatchController.step_gpu(controller, gpu_uuid, **kwargs)
        if tick[0] == lost_ack_tick:
            ledger.call("claim", "original-binding")
            pytest.fail("lost acknowledgement must retain the dirty frame")
        return {"state": "drained"}

    controller.step_gpu = step
    controller.snapshot = lambda: {
        "campaign": ledger.snapshot(), "coordinator_available": ledger.available,
        # Even a retained success-looking projection must never authorize
        # completion while its refresh is unavailable.
        "batch": {"terminal": True, "successful": True, "planned_groups": 1,
                  "accepted_groups": 1, "unresolved_attempts": []},
        "publication": {},
    }

    def drained(status):
        completion_checks.append(deepcopy(status))
        assert not status.get("status_refresh_error")
        return status["campaign"]["marker"] == "fresh"

    monkeypatch.setattr(controller_module, "work_drained", drained)
    monkeypatch.setattr(controller_module, "_notify", notifications.append)
    monkeypatch.setattr(controller_module, "_persist_status",
                        lambda current, status: statuses.append(deepcopy(status)))
    monkeypatch.setattr(controller_module, "_final_status",
                        lambda *a, **kw: finalized.append(tick[0]))
    result = controller_module.serve(controller, poll_s=0.001)
    assert result["campaign"] == {"marker": "fresh"}
    assert result["coordinator_available"] is True
    assert not ledger._cache_dirty
    assert writes == [("original-binding",)]
    assert offline == [(lost_ack_tick + 1, "gpu")]
    assert node.owner is original_owner
    assert finalized == [recovered_tick]
    assert notifications.count("READY=1") == 1
    assert notifications.count("STOPPING=1") == 1
    degraded = [row for row in statuses if row.get("status_refresh_error")]
    if prior_status:
        assert len(degraded) == 2
        assert all(row["controller"]["state"] == "running" for row in degraded)
        assert all(row["coordinator_available"] is False for row in degraded)
        assert all(row["campaign"] == {"marker": "original"} for row in degraded)
        assert all("snapshot_last_success_at_unix" in row for row in degraded)
        for row in degraded:
            assert row["observed_at_unix"] == statuses[0]["observed_at_unix"]
            assert row["controller_heartbeat_at_unix"] >= row["observed_at_unix"]
            assert not terminal_ready(row)
            projected = fleet._batch(
                {"plan": {"schema": "robotactile.queue-node.v1", "planned_groups": 1}}, row
            )
            assert not projected["terminal"] and not projected["successful"]
    else:
        assert not degraded  # no invented first scientific snapshot
        assert len(statuses) == 1
    assert "status_refresh_error" not in result
    assert "snapshot_last_success_at_unix" not in result
    assert "controller_heartbeat_at_unix" not in result


def test_prefetch_cannot_replace_newer_synchronous_read(queue, monkeypatch):
    ledger, frame = queue
    started, release = threading.Event(), threading.Event()

    def request(*args):
        started.set()
        assert release.wait(2)
        return deepcopy(frame)

    monkeypatch.setattr(ledger, "_request", request)
    try:
        ledger.begin_tick()
        assert started.wait(1)
        fresh = {**frame, "snapshot": {"marker": "newer"}}
        ledger._remember("node_view", (), {}, fresh)
    finally:
        release.set()
    ledger._read_future.result(timeout=1)
    ledger._read_retry_at = float("inf")
    ledger.begin_tick()
    assert ledger.snapshot() == {"marker": "newer"}


def test_report_failure_does_not_change_scheduling_availability(queue, monkeypatch):
    ledger, _ = queue
    failed = threading.Event()

    def request(*args):
        failed.set()
        raise ConnectionError("report-only outage")

    monkeypatch.setattr(ledger, "_request", request)
    ledger.report_node({"observed_at_unix": 1})
    assert failed.wait(1)
    ledger.close()
    assert ledger.available
    assert ledger._report_error == "ConnectionError"


def test_close_drains_latest_terminal_report(queue, monkeypatch):
    ledger, _ = queue
    started, release = threading.Event(), threading.Event()
    sent = []

    def request(method, args, kwargs):
        if not sent:
            started.set()
            assert release.wait(2)
        sent.append(args[0])

    monkeypatch.setattr(ledger, "_request", request)
    ledger.report_node({"observed_at_unix": 1})
    assert started.wait(1)
    ledger.report_node({"observed_at_unix": 2, "controller": {"state": "stopped"}})
    release.set()
    ledger.close()
    assert [row["observed_at_unix"] for row in sent] == [1, 2]
    assert not ledger._report_thread.is_alive()


def test_closing_retries_one_transient_failure_and_delivers_terminal(queue, monkeypatch):
    ledger, _ = queue
    started, release = threading.Event(), threading.Event()
    attempts = []

    def request(method, args, kwargs):
        attempts.append(deepcopy(args[0]))
        if len(attempts) == 1:
            started.set()
            assert release.wait(2)
            raise ConnectionError("temporary report failure")

    monkeypatch.setattr(ledger, "_request", request)
    terminal = {"observed_at_unix": 7, "controller": {"state": "stopped"}}
    ledger.report_node(terminal)
    assert started.wait(1)
    release.set()
    ledger.close()
    assert attempts == [terminal, terminal]
    assert ledger._report_sent_at == 7
    assert ledger._report_error is None
    assert ledger._report_latest is None


def test_failed_old_report_retries_newest_snapshot_only(queue, monkeypatch):
    ledger, _ = queue
    started, release = threading.Event(), threading.Event()
    attempts = []

    def request(method, args, kwargs):
        attempts.append(args[0]["observed_at_unix"])
        if len(attempts) == 1:
            started.set()
            assert release.wait(2)
            raise ConnectionError("lost acknowledgement")

    monkeypatch.setattr(ledger, "_request", request)
    ledger.report_node({"observed_at_unix": 1})
    assert started.wait(1)
    ledger.report_node({"observed_at_unix": 2})
    release.set()
    ledger.close()
    assert attempts == [1, 2]
    assert ledger._report_sent_at == 2


def test_persistent_report_failure_closes_with_budget_and_retains_local_terminal(queue, monkeypatch, tmp_path):
    ledger, _ = queue
    attempts = []

    def request(method, args, kwargs):
        attempts.append(time.monotonic())
        raise ConnectionError("persistent outage")

    monkeypatch.setattr(ledger, "_request", request)
    controller = SimpleNamespace(state_dir=tmp_path, queue_ledger=ledger)
    terminal = {"observed_at_unix": 9, "controller": {"state": "stopped"}}
    _persist_status(controller, terminal)
    started = time.monotonic()
    ledger.close()
    assert time.monotonic() - started < 2
    ledger._report_thread.join(timeout=0.1)
    assert not ledger._report_thread.is_alive()
    assert 1 <= len(attempts) <= 3
    assert ledger._report_sent_at is None
    assert ledger._report_error == "ConnectionError"
    assert ledger._report_latest == terminal
    assert json.loads((tmp_path / "status.json").read_text()) == terminal


@pytest.fixture
def endpoint(plans):
    plan, _, root = plans
    value = Coordinator(root, plan)
    token = "x" * 32
    server = coordinator_server(value, {"source": token})
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield value, f"http://127.0.0.1:{server.server_port}", token
    finally:
        server.shutdown()
        server.server_close()
        thread.join(1)
        value.close()


def test_large_report_gzip_roundtrip_preserves_content_and_terminal(endpoint, monkeypatch):
    value, url, token = endpoint
    ledger = QueueLedger(url, "source", token=token, expected_sha256=content_hash(value.plan))
    requests = []
    original = urllib.request.urlopen

    def capture(request, **kwargs):
        requests.append(request)
        return original(request, **kwargs)

    monkeypatch.setattr(urllib.request, "urlopen", capture)
    snapshot = {"node": {"node_id": "source"}, "observed_at_unix": 123,
                "controller": {"state": "stopped"}, "payload": "abc" * 100000}
    ledger.report_node(snapshot)
    ledger.close()
    report_request = requests[0]
    assert report_request.get_header("Content-encoding") == "gzip"
    assert len(report_request.data) < 3000
    stored = next(iter(value.ledgers.values())).db.execute(
        "SELECT document FROM node_snapshots WHERE node_id='source'"
    ).fetchone()[0]
    assert json.loads(stored) == snapshot


@pytest.mark.parametrize("encoding,payload,expected", [
    ("gzip", gzip.compress(b"x" * (coordinator._MAX_BYTES + 1)), 413),
    ("gzip", b"invalid gzip", 400),
    ("gzip", gzip.compress(b"{}")[:-2], 400),
    ("gzip", gzip.compress(b"{}") + b"trailing", 400),
    ("br", b"{}", 415),
], ids=["oversized", "malformed", "truncated", "trailing", "unsupported"])
def test_invalid_compressed_requests_rejected_before_coordinator(endpoint, encoding, payload, expected):
    value, url, token = endpoint
    request = urllib.request.Request(url, payload, {
        "Authorization": "Bearer " + token, "Content-Encoding": encoding,
    })
    with pytest.raises(urllib.error.HTTPError) as exc:
        urllib.request.urlopen(request, timeout=1)
    assert exc.value.code == expected
    assert not value._attempts()


def test_identity_request_remains_compatible(endpoint):
    value, url, token = endpoint
    ledger = QueueLedger(url, "source", token=token, expected_sha256=content_hash(value.plan))
    try:
        assert ledger.call("descriptor") == value.plan
    finally:
        ledger.close()


def test_health_is_readonly_queue_identity_without_authentication(endpoint, monkeypatch):
    value, url, _ = endpoint

    def forbidden(*args, **kwargs):
        raise AssertionError("health must not access coordinator operations")

    monkeypatch.setattr(value, "call", forbidden)
    with urllib.request.urlopen(url + "/healthz", timeout=2) as response:
        assert response.status == 200
        assert json.load(response) == {
            "schema": "robotactile.coordinator-health.v1",
            "queue_sha256": content_hash(value.plan),
        }
    assert not value._attempts()
    with pytest.raises(urllib.error.HTTPError) as exc:
        urllib.request.urlopen(url + "/", timeout=2)
    assert exc.value.code == 404


def test_eight_pending_admissions_are_distinct_without_claiming_or_weakening_authority(plans):
    plan, _, root = plans
    document = plan["contexts"][0]["protocol"]
    document["seeds"] = list(range(1, 9))
    protocol = FrozenProtocol.from_dict(document)
    plan["groups"] = [
        {"key": {"protocol_sha256": key.protocol_sha256, "model": key.model,
                 "task": key.task, "seed": key.seed}, "attempt_id": f"attempt-{key.seed}"}
        for key in protocol.group_keys()
    ]
    lanes = [{"gpu": i, "gpu_uuid": f"GPU-{i}"} for i in range(8)]
    plan["nodes"]["source"]["lanes"] = lanes
    value = Coordinator(root, plan)
    ledger = QueueLedger(value, "source", expected_sha256=content_hash(plan))
    controller = object.__new__(BatchController)
    controller.queue_ledger, controller._inflight, controller.jobs = ledger, {}, ()
    try:
        scheduling_tests.enroll(value)
        selected = []
        for lane in lanes:
            job, new = controller._select(ledger, lane["gpu_uuid"])
            assert new
            selected.append(job)
            controller._inflight[lane["gpu_uuid"]] = (job, "admit", None)
        assert len({job.binding.key for job in selected}) == 8
        assert value._attempts() == []
        assert value.completion()["accepted_groups"] == 0
        assert len(value._allocations()) == 0
        # Releasing an unclaimed local admission makes its original candidate
        # available again; no permanent scheduling exclusion was persisted.
        controller._inflight.pop("GPU-3")
        resumed, new = controller._select(ledger, "GPU-3")
        assert new and resumed.binding == selected[3].binding
        # A local reservation is not authority; the original atomic claim is.
        ledger.claim(selected[0].binding)
        competing = value._candidate(selected[0].binding.key, "source", lanes[1])
        with pytest.raises(LeaseConflict):
            value.call("source", "claim", competing)
        assert len(value._attempts()) == 1
        assert value.completion()["accepted_groups"] == 0
        # Exclusions never hide an already-owned active lane.
        assert ledger.next_job("GPU-0", exclude_keys=[selected[0].binding.key.token]).binding == selected[0].binding
    finally:
        ledger.close()
        value.close()
