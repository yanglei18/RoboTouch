"""CPU-only recovery admission and bounded, redacted RPC observations."""

import json
import threading
import urllib.error
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, replace

import pytest
import test_scheduling_transfer as scheduling

from robotactile.coordinator import Coordinator, QueueLedger
from robotactile.protocol import canonical_json, content_hash
from robotactile.results import CleanupReceipt, ExecutionOwner, Failure, FailureKind
from robotactile.retry import QueueRecoveryPolicy, RetryPolicy

plans = scheduling.plans


@pytest.fixture
def failed(plans):
    plan, _, root = plans
    plan["groups"] = plan["groups"][:1]
    coordinator = Coordinator(
        root, plan, recovery_policy=QueueRecoveryPolicy(enabled=True, base_delay_s=0)
    )
    scheduling.enroll(coordinator)
    job = coordinator.call("source", "next_job", "GPU-test")
    coordinator.call("source", "claim", job)
    binding = job["binding"]
    ledger = coordinator.ledgers[binding.key.protocol_sha256]
    finish_failure(ledger, binding)
    yield coordinator, ledger, binding
    coordinator.close()


def finish_failure(ledger, binding, code="transport_unavailable"):
    owner = ExecutionOwner(
        binding.sha256, "source", "boot", "GPU-test", 1, "unit", "a" * 64
    )
    receipt = CleanupReceipt(owner, 100.0, True, True, True, True, True)
    failure = Failure(code, FailureKind.TRANSIENT)
    ledger.bind_execution(binding, owner)
    ledger.require_publication(binding, "b" * 64)
    ledger.queue_publication(binding, receipt, None)
    ledger.record_publication(
        binding,
        package_sha256="c" * 64,
        validator_sha256="b" * 64,
        results=(),
        failure=failure,
    )
    ledger.reconcile(
        binding, receipt, results=(), failure=failure, retry=RetryPolicy(max_attempts=1)
    )


@pytest.mark.parametrize(
    "change,reason",
    [
        ("owner", "execution_owner_missing"),
        ("receipt", "cleanup_receipt_missing"),
        ("publication", "publication_missing"),
        ("status", "publication_not_published"),
        ("package", "publication_package_missing"),
        ("verified", "cleanup_unverified"),
        ("health", "gpu_health_unverified"),
        ("mismatch", "publication_receipt_mismatch"),
    ],
)
def test_gates_share_read_only_explanation(failed, change, reason):
    coordinator, ledger, binding = failed
    # Mutate only this test's temporary database to represent individual gates.
    with ledger.db:
        if change == "owner":
            ledger.db.execute("DELETE FROM supervised_executions")
        elif change == "receipt":
            ledger.db.execute("UPDATE supervised_executions SET receipt=NULL")
        elif change == "publication":
            ledger.db.execute("DELETE FROM publications")
        elif change == "status":
            ledger.db.execute("UPDATE publications SET status='queued'")
        elif change == "package":
            ledger.db.execute("UPDATE publications SET package_sha256=NULL")
        elif change == "mismatch":
            ledger.db.execute("UPDATE publications SET receipt=NULL")
        else:
            receipt = json.loads(
                ledger.db.execute(
                    "SELECT receipt FROM supervised_executions"
                ).fetchone()[0]
            )
            receipt["unit_stopped" if change == "verified" else "gpu_healthy"] = False
            ledger.db.execute(
                "UPDATE supervised_executions SET receipt=?", (canonical_json(receipt),)
            )
    before = list(ledger.db.iterdump())
    assert ledger.recovery_blocker(binding, coordinator.recovery_policy) == reason
    assert list(ledger.db.iterdump()) == before
    assert not ledger.schedule_recovery(binding, coordinator.recovery_policy)
    assert list(ledger.db.iterdump()) == before
    assert coordinator.completion()["recovery_blockers"] == {binding.attempt_id: reason}


@pytest.mark.parametrize(
    "authorization,reason",
    [
        (None, "authorization_required"),
        ("wrong", "authorization_code_mismatch"),
        ("custom_failure", None),
    ],
)
def test_authorization_matches_scheduling(failed, authorization, reason):
    coordinator, ledger, binding = failed
    with ledger.db:
        ledger.db.execute(
            "UPDATE attempts SET failure=?",
            (
                canonical_json(
                    asdict(Failure("custom_failure", FailureKind.DETERMINISTIC))
                ),
            ),
        )
    assert (
        ledger.recovery_blocker(
            binding, coordinator.recovery_policy, authorized_code=authorization
        )
        == reason
    )
    assert ledger.schedule_recovery(
        binding, coordinator.recovery_policy, authorized_code=authorization
    ) is (reason is None)


def test_pending_retry_not_exhausted_and_terminal_failure_not_success(failed):
    coordinator, ledger, binding = failed
    status = coordinator.completion()
    assert status["group_states"] == {"retryable": 1}
    assert status["recovery_pending_groups"] == 1
    assert not status["terminal"] and not status["successful"]
    assert status["recovery_blockers"] == {}
    coordinator.recovery_policy = replace(coordinator.recovery_policy, max_attempts=1)
    status = coordinator.completion()
    assert status["terminal"] and not status["successful"]
    assert status["recovery_pending_groups"] == 0
    assert status["recovery_blockers"] == {
        binding.attempt_id: "attempt_budget_exhausted"
    }


def test_repeated_failure_preserves_finite_policy(failed):
    coordinator, ledger, binding = failed
    assert ledger.schedule_recovery(binding, coordinator.recovery_policy)
    following = replace(
        binding, attempt_id="second-attempt", output_uri=binding.output_uri + "-second"
    )
    ledger.claim(following)
    finish_failure(ledger, following)
    assert (
        ledger.recovery_blocker(following, coordinator.recovery_policy)
        == "repeated_failure_code"
    )
    assert not ledger.schedule_recovery(following, coordinator.recovery_policy)
    assert (
        ledger.recovery_blocker(binding, coordinator.recovery_policy)
        == "not_latest_attempt"
    )


@pytest.mark.parametrize(
    "enabled,kind,reason",
    [
        (False, FailureKind.TRANSIENT, "recovery_disabled"),
        (True, FailureKind.PROTOCOL, "failure_not_retryable"),
        (True, FailureKind.CLEANUP, "failure_not_retryable"),
    ],
)
def test_policy_denials_are_explicit(failed, enabled, kind, reason):
    coordinator, ledger, binding = failed
    policy = replace(coordinator.recovery_policy, enabled=enabled)
    with ledger.db:
        ledger.db.execute(
            "UPDATE attempts SET failure=?",
            (canonical_json(asdict(Failure("transport_unavailable", kind))),),
        )
    assert ledger.recovery_blocker(binding, policy) == reason
    assert not ledger.schedule_recovery(binding, policy)


@pytest.mark.parametrize(
    "error,category",
    [
        (
            urllib.error.HTTPError("http://secret", 503, "secret", {}, None),
            "http_error",
        ),
        (ConnectionError("secret"), "connection_error"),
        (ValueError("secret"), "request_rejected"),
    ],
)
def test_rpc_failure_classes_do_not_expose_messages(
    failed, monkeypatch, error, category
):
    coordinator, _, _ = failed
    queue = QueueLedger(
        coordinator, "source", expected_sha256=content_hash(coordinator.plan)
    )

    def request(*args):
        raise error

    monkeypatch.setattr(queue, "_request_http", request)
    try:
        with pytest.raises(type(error)):
            queue._request("node_view", (), {})
        status = queue.transport_status()
        assert status["rpc"]["last_call"]["failure_category"] == category
        assert "secret" not in json.dumps(status)
        assert status["available"] is True
    finally:
        queue.close()


def test_rpc_overlapping_records_are_bounded(failed, monkeypatch):
    coordinator, _, _ = failed
    queue = QueueLedger(
        coordinator, "source", expected_sha256=content_hash(coordinator.plan)
    )
    barrier, release = threading.Barrier(21), threading.Event()

    def request(*args):
        barrier.wait(timeout=5)
        assert release.wait(5)
        return None

    monkeypatch.setattr(queue, "_request_http", request)
    try:
        with ThreadPoolExecutor(max_workers=20) as pool:
            futures = [
                pool.submit(queue._request, "node_view", (), {}) for _ in range(20)
            ]
            try:
                barrier.wait(timeout=5)
                assert len(queue.transport_status()["rpc"]["inflight"]) == 16
            finally:
                release.set()
            for future in futures:
                future.result(timeout=5)
        assert queue.transport_status()["rpc"]["inflight"] == []
        assert queue.transport_status()["rpc"]["last_call"]["outcome"] == "succeeded"
    finally:
        release.set()
        queue.close()


def test_rpc_observation_thread_safe_and_redacted(failed, monkeypatch):
    coordinator, _, _ = failed
    queue = QueueLedger(
        coordinator, "source", expected_sha256=content_hash(coordinator.plan)
    )
    started, release = threading.Event(), threading.Event()

    def request(method, args, kwargs):
        started.set()
        assert release.wait(2)
        raise TimeoutError("secret credential and request body")

    monkeypatch.setattr(queue, "_request_http", request)
    errors = []

    def report():
        try:
            queue._request("report_node", ({"token": "secret"},), {})
        except TimeoutError:
            errors.append(True)

    thread = threading.Thread(target=report)
    try:
        thread.start()
        assert started.wait(2)
        snapshot = queue.transport_status()
        assert snapshot["rpc"]["inflight"][0]["method"] == "report_node"
        assert snapshot["rpc"]["inflight"][0]["outcome"] == "inflight"
        assert "secret" not in json.dumps(snapshot)
        release.set()
        thread.join(2)
        assert errors == [True]
        snapshot = queue.transport_status()
        assert snapshot["available"] is True
        assert snapshot["rpc"]["inflight"] == []
        last = snapshot["rpc"]["last_call"]
        assert last["outcome"] == "failed" and last["failure_category"] == "timeout"
        assert (
            last["duration_s"] >= 0 and last["ended_at_unix"] >= last["started_at_unix"]
        )
        assert "secret" not in json.dumps(snapshot)
        monkeypatch.setattr(queue, "_request_http", lambda *args: {})
        queue._request("node_view", (), {})
        assert queue.transport_status()["rpc"]["last_call"]["outcome"] == "succeeded"
    finally:
        release.set()
        thread.join(2)
        queue.close()
