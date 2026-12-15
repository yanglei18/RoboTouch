"""CPU control-loop integration: resource refresh, publication, and stop reports."""

import threading
import time
from copy import deepcopy
from dataclasses import asdict
from types import SimpleNamespace

import pytest
import test_scheduling_transfer as scheduling_tests
from test_controller_rpc_nonblocking import SyntheticExecutor, synthetic_validator

from robotactile import controller as control_module
from robotactile.artifacts import ArtifactStore, read_json
from robotactile.coordinator import Coordinator, QueueLedger, coordinator_server
from robotactile.linux_executor import GPUState
from robotactile.protocol import FrozenProtocol, content_hash
from robotactile.supervisor import NodeSupervisor

source_plans = scheduling_tests.plans


class LoopController:
    def __init__(self, state_dir, states, *, successful=True):
        self.state_dir = state_dir
        self.nodes = {"GPU-fixture": object()}
        self._inflight = {}
        self.states = states
        self.calls = []
        self.successful = successful
        self.publisher = SimpleNamespace(closed=False, close=self.close_publication)
        self.on_step = lambda: None

    def close_publication(self):
        self.publisher.closed = True

    def step_gpu(self, uuid, **kwargs):
        self.calls.append((uuid, kwargs))
        assert len(self.calls) <= len(self.states), "loop did not finish/respond to stop"
        value = self.states[len(self.calls) - 1]
        self.on_step()
        if isinstance(value, Exception):
            raise value
        return {"state": value, "phase": "refresh" if value.startswith("resource_") else value}

    def snapshot(self):
        value = self.states[len(self.calls) - 1]
        terminal = value == "accepted"
        return {
            "batch": {"terminal": terminal, "successful": terminal and self.successful,
                      "unresolved_attempts": []},
            "publication": {"workers_closed": self.publisher.closed,
                            "inflight_attempt_id": "original-attempt" if value == "finalizing" else None},
            "attempts": [],
        }


@pytest.fixture
def loop_environment(monkeypatch):
    handlers, reports = {}, []

    def install(signum, handler):
        previous = handlers.get(signum)
        handlers[signum] = handler
        return previous

    original = control_module._persist_status

    def persist(controller, snapshot):
        reports.append(deepcopy(snapshot))
        original(controller, snapshot)

    monkeypatch.setattr(control_module.signal, "signal", install)
    monkeypatch.setattr(control_module, "_notify", lambda message: None)
    monkeypatch.setattr(control_module, "_persist_status", persist)
    return handlers, reports


def test_resource_blocked_and_refresh_wait_keep_same_controller_until_accepted(
    tmp_path, loop_environment,
):
    _, reports = loop_environment
    states = ["resource_blocked", "resource_wait", "resource_wait", "resource_blocked",
              "assigned", "running", "finalizing", "accepted"]
    controller = LoopController(tmp_path, states)
    result = control_module.serve(controller, poll_s=.001)
    assert len(controller.calls) == len(states)
    assert result["controller"]["outcome"] == "accepted"
    assert result["controller"]["stop_reason"] == "completed"
    assert result["controller"]["terminal_verified"] is True
    assert controller.publisher.closed
    assert {row["controller"]["pid"] for row in reports} == {result["controller"]["pid"]}
    assert all(row["controller"]["state"] == "running" for row in reports[:-1])
    assert all(row["controller"]["phase"] == "resource_wait" for row in reports[:4])
    assert reports[-2]["lanes"]["GPU-fixture"]["state"] == "accepted"
    assert read_json(tmp_path / "status.json")["controller"]["stop_reason"] == "completed"


@pytest.mark.parametrize("waiting_state", ["resource_wait", "resource_blocked"])
def test_operator_stop_while_resource_waiting_is_explicit_and_responsive(
    tmp_path, loop_environment, waiting_state,
):
    handlers, _ = loop_environment
    controller = LoopController(tmp_path, [waiting_state] * 4)

    def stop_after_four_ticks():
        if len(controller.calls) == 4:
            handlers[control_module.signal.SIGTERM](control_module.signal.SIGTERM, None)

    controller.on_step = stop_after_four_ticks
    result = control_module.serve(controller, poll_s=.001)
    assert len(controller.calls) == 4
    assert result["controller"]["stop_reason"] == "operator_stop"
    assert result["controller"]["stop_signal"] == "SIGTERM"
    assert result["controller"]["previous_phase"] == "resource_wait"
    assert result["controller"]["terminal_verified"] is False
    assert result["controller"]["outcome"] == "interrupted"  # legacy compatibility
    assert not controller.publisher.closed


def test_fatal_lane_still_exits_with_failure_reason(tmp_path, loop_environment):
    controller = LoopController(tmp_path, [ValueError("invalid infrastructure identity")])
    result = control_module.serve(controller, poll_s=.001)
    assert len(controller.calls) == 1
    assert result["controller"]["stop_reason"] == "controller_error"
    assert result["controller"]["stop_signal"] is None
    assert result["lanes"]["GPU-fixture"]["state"] == "controller_error"


def test_once_still_returns_one_resource_wait_tick(tmp_path, loop_environment):
    controller = LoopController(tmp_path, ["resource_blocked"])
    result = control_module.serve(controller, poll_s=.001, once=True)
    assert len(controller.calls) == 1
    assert result["controller"]["stop_reason"] == "single_tick"
    assert not controller.publisher.closed


def test_terminal_blocked_result_keeps_legacy_completion(tmp_path, loop_environment):
    controller = LoopController(tmp_path, ["accepted"], successful=False)
    result = control_module.serve(controller, poll_s=.001)
    assert result["controller"]["outcome"] == "blocked"
    assert result["controller"]["terminal_verified"] is True
    assert result["controller"]["stop_reason"] == "completed"


def test_real_queue_resource_refresh_backfills_and_publishes_without_restart(
    tmp_path, source_plans, loop_environment, monkeypatch,
):
    """Real HTTP/SQLite/async admission and publication; synthetic CPU executor."""
    plan = deepcopy(source_plans[0])
    protocol = FrozenProtocol.from_dict({**plan["contexts"][0]["protocol"], "seeds": [1]})
    plan["contexts"][0]["protocol"] = protocol.document
    plan["groups"] = [{"key": asdict(key), "attempt_id": "recovered-resource"}
                      for key in protocol.group_keys()]
    lane = plan["nodes"]["source"]["lanes"][0]

    class RecoveringExecutor(SyntheticExecutor):
        available = False

        def probe(self, uuid):
            return GPUState(True, True) if self.available else GPUState(False, False, "temporary resource unavailable")

        def inspect(self, owner):
            if owner in self.starts:
                self.finished.add(owner.sha256)
            return super().inspect(owner)

    executor = RecoveringExecutor()
    node = NodeSupervisor(tmp_path / "physical-node", "source", executor)
    assert not node.refresh_device(lane["gpu_uuid"])
    backend = Coordinator(tmp_path / "central", plan)
    server = coordinator_server(backend, {"source": "x" * 32})
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    ledger = QueueLedger(
        f"http://127.0.0.1:{server.server_port}", "source", token="x" * 32,
        expected_sha256=content_hash(plan), timeout_s=3,
    )
    ledger.enroll({"queue_sha256": content_hash(plan), "sources": []})
    store = ArtifactStore(tmp_path / "artifacts", validator=synthetic_validator,
                          validator_sha256="e" * 64, max_files=100, max_bytes=1000)
    controller = control_module.BatchController(
        protocol=protocol, state_dir=tmp_path / "queue-controller",
        exchange_dir=tmp_path / "queue-exchange", jobs=(),
        nodes={lane["gpu_uuid"]: node}, store=store, queue_ledger=ledger,
    )
    waiting, pids = [], set()
    persist = control_module._persist_status
    deadline = time.monotonic() + 10

    def recover_after_wait(current, snapshot):
        assert time.monotonic() < deadline, "same controller did not recover within CPU test bound"
        pids.add(snapshot["controller"]["pid"])
        if snapshot.get("lanes", {}).get(lane["gpu_uuid"], {}).get("state") == "resource_wait":
            waiting.append(snapshot)
            if len(waiting) >= 3:
                executor.available = True
        persist(current, snapshot)

    monkeypatch.setattr(control_module, "_persist_status", recover_after_wait)
    try:
        result = control_module.serve(controller, poll_s=.005)
        assert len(waiting) >= 3 and len(pids) == 1
        assert len(executor.starts) == 1 and not executor.stops
        assert backend.call("source", "completion")["accepted_groups"] == 1
        assert result["controller"]["outcome"] == "accepted"
        assert result["controller"]["stop_reason"] == "completed"
        assert result["publication"]["workers_closed"] is True
        assert not store.reserved_bindings()
    finally:
        controller.close()
        server.shutdown()
        server.server_close()
        thread.join(2)
        backend.close()
