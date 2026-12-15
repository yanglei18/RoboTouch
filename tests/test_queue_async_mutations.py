"""Raw RPC groups never hold control work or install background cache frames."""

import threading
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from types import SimpleNamespace

import pytest

from robotactile.coordinator import QueueLedger, QueueViewPending
from robotactile.ledger import LeaseConflict
from robotactile.protocol import content_hash


@pytest.fixture
def queue(monkeypatch):
    plan = {"contexts": []}
    frame = {
        "attempts": [], "allocations": [], "missing": [], "publication_jobs": [],
        "snapshot": {"marker": "original"}, "completion": {},
    }
    monkeypatch.setattr(QueueLedger, "_request", lambda self, method, args, kwargs:
                        plan if method == "descriptor" else deepcopy(frame))
    ledger = QueueLedger("http://127.0.0.1:1", "node",
                         expected_sha256=content_hash(plan), timeout_s=0.02)
    with ThreadPoolExecutor(max_workers=2) as pool:
        yield ledger, pool, frame
    ledger.close()


def test_slow_group_returns_without_waiting_and_runs_in_order(queue, monkeypatch):
    ledger, pool, _ = queue
    entered, release = threading.Event(), threading.Event()
    observed = []
    control_thread = threading.get_ident()

    def request(method, args, kwargs):
        assert threading.get_ident() != control_thread
        observed.append((method, args, kwargs))
        if method == "claim":
            entered.set()
            assert release.wait(2)
        return method

    monkeypatch.setattr(ledger, "_request", request)
    args = {"payload": "original"}
    future = ledger.start_calls(pool, (("claim", (args,), {}),
                                     ("require_publication", ("binding",), {})))
    try:
        assert entered.wait(1)
        args["payload"] = "changed"
        assert not future.done()
        with pytest.raises(QueueViewPending):
            ledger.finish_calls(future)
        assert ledger._cache_dirty
        assert ledger.transport_status()["read"]["pending_call_groups"] == 1
    finally:
        release.set()
    future.result(timeout=1)
    assert ledger.finish_calls(future) == ("claim", "require_publication")
    assert observed[0][1] == ({"payload": "original"},)
    assert [row[0] for row in observed] == ["claim", "require_publication"]
    assert ledger._cache_dirty and not ledger._pending_calls
    with pytest.raises(ValueError, match="already consumed"):
        ledger.finish_calls(future)


def test_lost_ack_is_not_retried_and_stops_remaining_group(queue, monkeypatch):
    ledger, pool, _ = queue
    calls = []

    def request(method, args, kwargs):
        calls.append(method)
        raise ConnectionError("committed, reply lost")

    monkeypatch.setattr(ledger, "_request", request)
    generation = ledger._generation
    future = ledger.start_calls(pool, (("publication_error", ("binding",), {}),
                                     ("reconcile", ("binding",), {})))
    with pytest.raises(ConnectionError):
        future.result(timeout=1)
    # Raw completion changes no facade state before the control path consumes it.
    assert ledger.available
    with pytest.raises(ConnectionError):
        ledger.finish_calls(future)
    assert calls == ["publication_error"]
    assert not ledger.available and ledger._cache_dirty
    assert ledger._generation == generation + 2


@pytest.mark.parametrize("method", ["record_progress", "bind_execution"])
def test_only_progress_conflict_is_ignored(queue, monkeypatch, method):
    ledger, pool, _ = queue
    calls = []

    def request(current, args, kwargs):
        calls.append(current)
        if current == method:
            raise LeaseConflict("original state changed")
        return "queued"

    monkeypatch.setattr(ledger, "_request", request)
    future = ledger.start_calls(pool, ((method, ("binding",), {}),
                                     ("queue_publication", ("binding",), {})))
    if method == "record_progress":
        future.result(timeout=1)
        assert ledger.finish_calls(future) == (None, "queued")
        assert calls == [method, "queue_publication"]
    else:
        with pytest.raises(LeaseConflict):
            future.result(timeout=1)
        with pytest.raises(LeaseConflict):
            ledger.finish_calls(future)
        assert calls == [method]


def test_prefetch_started_before_write_cannot_clean_cache(queue, monkeypatch):
    ledger, pool, frame = queue
    entered, release = threading.Event(), threading.Event()

    def request(method, args, kwargs):
        if method == "node_view":
            entered.set()
            assert release.wait(2)
            return deepcopy(frame)
        return None

    monkeypatch.setattr(ledger, "_request", request)
    ledger.begin_tick()
    assert entered.wait(1)
    read = ledger._read_future
    future = ledger.start_calls(pool, (("claim", ("binding",), {}),))
    future.result(timeout=1)
    try:
        # Even a completed write awaits control-thread acknowledgement consumption.
        assert ledger._writes_pending()
        ledger._remember("node_view", (), {}, frame)
        assert ledger._cache_dirty
        ledger.finish_calls(future)
    finally:
        release.set()
    read.result(timeout=1)
    ledger._read_retry_at = float("inf")
    ledger.begin_tick()
    assert ledger._cache_dirty
    assert ledger._cache["snapshot"] == {"marker": "original"}
    ledger._read_retry_at = 0
    ledger.begin_tick()
    ledger._read_future.result(timeout=1)
    ledger.begin_tick()
    assert not ledger._cache_dirty


@pytest.mark.parametrize("read_method", ["snapshot", "job"])
def test_dirty_tick_read_only_defers_without_synchronous_rpc(queue, monkeypatch, read_method):
    ledger, _, _ = queue
    entered, release = threading.Event(), threading.Event()
    control_thread = threading.get_ident()

    def request(method, args, kwargs):
        assert threading.get_ident() != control_thread
        entered.set()
        assert release.wait(2)
        raise ConnectionError("view unavailable")

    monkeypatch.setattr(ledger, "_request", request)
    ledger._cache_dirty = True
    ledger._in_tick = True
    try:
        with pytest.raises(QueueViewPending):
            if read_method == "snapshot":
                ledger.snapshot()
            else:
                ledger.job(SimpleNamespace(host="node", sha256="missing"))
        assert entered.wait(1)
        assert ledger._cache_dirty
    finally:
        release.set()
    with pytest.raises(ConnectionError):
        ledger._read_future.result(timeout=1)
    ledger.begin_tick()
    assert not ledger.available and ledger._cache_dirty
    assert ledger._read_failures == 1


def test_explicit_out_of_tick_dirty_read_keeps_synchronous_compatibility(queue, monkeypatch):
    ledger, _, frame = queue
    calls = []
    monkeypatch.setattr(ledger, "_request", lambda method, args, kwargs:
                        calls.append(method) or deepcopy(frame if method == "node_view" else frame[method]))
    ledger._cache_dirty = True
    assert ledger.snapshot() == frame["snapshot"]
    # Explicit reads retain their existing endpoint behavior.
    assert calls == ["snapshot"]
    ledger.call("node_view")
    assert not ledger._cache_dirty


def test_close_preserves_facade_until_raw_mutation_stops(queue, monkeypatch):
    ledger, pool, _ = queue
    entered, release = threading.Event(), threading.Event()

    def request(*args):
        entered.set()
        assert release.wait(2)
        return None

    monkeypatch.setattr(ledger, "_request", request)
    future = ledger.start_calls(pool, (("claim", ("binding",), {}),))
    try:
        assert entered.wait(1)
        with pytest.raises(RuntimeError, match="ownership retained"):
            ledger.close()
        assert not ledger._closed
    finally:
        release.set()
    future.result(timeout=1)
    ledger.finish_calls(future)
    ledger.close()
    assert ledger._closed
