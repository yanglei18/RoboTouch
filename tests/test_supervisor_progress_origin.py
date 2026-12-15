"""New owners start progress time at dispatch without extending absolute runtime."""

import pytest

from robotactile.linux_executor import GPUState, Limits, Recipe, UnitState
from robotactile.protocol import GroupKey
from robotactile.results import ExecutionBinding
from robotactile.supervisor import AdmissionBlocked, NodeSupervisor


class Executor:
    limits = Limits(21600, 900, 20, 30, 45, 20)

    def __init__(self):
        self.starts = []
        self.on_start = lambda: None

    def boot_id(self):
        return "boot"

    def machine_id(self):
        return "machine"

    def probe(self, uuid):
        return GPUState(True, True)

    def start(self, owner, recipe, *, remaining_runtime_s):
        self.starts.append(remaining_runtime_s)
        self.on_start()
        return UnitState("invocation", True, False, False, False)


@pytest.fixture
def setup(tmp_path):
    clock = [100.0]
    executor = Executor()
    root = tmp_path / "node"
    node = NodeSupervisor(root, "node", executor, clock=lambda: clock[0])
    binding = ExecutionBinding(
        GroupKey("a" * 64, "model", "task", 1), "attempt", "node", 0,
        "/usr/bin/python3", str(tmp_path / "output"), *("a" * 64,) * 3,
    )
    owner = node.prepare(binding, "GPU-test")
    recipe = Recipe(("/usr/bin/python3",), str(tmp_path))
    return node, owner, binding, recipe, executor, clock


def test_delayed_prepare_launch_then_progress_deadline(setup):
    node, owner, _, recipe, executor, clock = setup
    original = node._load(owner)
    assert original["progress_origin"] == "launch_v1"
    clock[0] += 1500
    node.launch(owner, recipe)
    assert node._load(owner)["progress_at"] == 1600
    assert node._load(owner)["runtime_deadline"] == original["runtime_deadline"]
    assert executor.starts == [20100]
    clock[0] += 899
    node.progress(owner, 0, "actions_committed")
    clock[0] += 900
    with pytest.raises(AdmissionBlocked, match="deadline already elapsed"):
        node.progress(owner, 1, "actions_committed")


def test_launch_intent_persists_origin_before_ack_and_never_rearms(setup):
    node, owner, binding, recipe, executor, clock = setup
    clock[0] += 1500

    def slow_ack():
        record = node._load(owner)
        assert record["launch_requested"] and record["progress_at"] == 1600
        clock[0] += 50

    executor.on_start = slow_ack
    node.launch(owner, recipe)
    reopened = NodeSupervisor(node.root, "node", executor, clock=lambda: clock[0])
    assert reopened.prepare(binding, "GPU-test") == owner
    clock[0] += 100
    reopened.launch(owner, recipe)
    assert reopened._load(owner)["progress_at"] == 1600
    assert len(executor.starts) == 1
    clock[0] = 2500
    with pytest.raises(AdmissionBlocked, match="deadline already elapsed"):
        reopened.progress(owner, 0, "actions_committed")


@pytest.mark.parametrize("launched", [False, True])
def test_legacy_record_keeps_original_progress_origin(setup, launched):
    node, owner, binding, recipe, executor, clock = setup
    record = node._load(owner)
    del record["progress_origin"]
    node._save(owner, record)
    if launched:
        node.launch(owner, recipe)
    clock[0] += 1500
    reopened = NodeSupervisor(node.root, "node", executor, clock=lambda: clock[0])
    assert reopened.prepare(binding, "GPU-test") == owner
    reopened.launch(owner, recipe)
    assert reopened._load(owner)["progress_at"] == 100
    assert "progress_origin" not in reopened._load(owner)
    assert len(executor.starts) == 1
    with pytest.raises(AdmissionBlocked, match="deadline already elapsed"):
        reopened.progress(owner, 0, "actions_committed")


def test_runtime_hard_limit_still_starts_at_prepare(setup):
    node, owner, _, recipe, executor, clock = setup
    clock[0] += 21500
    node.launch(owner, recipe)
    assert executor.starts == [100]
    clock[0] += 100
    with pytest.raises(AdmissionBlocked, match="deadline already elapsed"):
        node.progress(owner, 0, "actions_committed")


def test_expired_runtime_never_launches_or_rebases(setup):
    node, owner, _, recipe, executor, clock = setup
    original = node._load(owner)
    clock[0] += 21600
    with pytest.raises(AdmissionBlocked, match="closed or expired"):
        node.launch(owner, recipe)
    assert node._load(owner) == original
    assert not executor.starts


def test_unknown_launch_is_closed_and_cannot_restart(setup):
    node, owner, _, recipe, executor, clock = setup
    clock[0] += 1500

    def lost_ack():
        raise TimeoutError("lost acknowledgement")

    executor.on_start = lost_ack
    with pytest.raises(AdmissionBlocked, match="launch uncertain"):
        node.launch(owner, recipe)
    record = node._load(owner)
    assert record["launch_requested"] and record["launch_closed"]
    assert record["progress_at"] == 1600
    assert record["stage"] == "launching"
    assert not record["receipt"]["unit_stopped"]
    assert "launch_unknown" in record["receipt"]["probe_error"]
    clock[0] += 100
    with pytest.raises(AdmissionBlocked, match="closed or expired"):
        node.launch(owner, recipe)
    assert node._load(owner) == record
    assert len(executor.starts) == 1


def test_crash_after_persisted_intent_does_not_rebase_on_recovery(setup):
    node, owner, _, recipe, executor, clock = setup
    clock[0] += 1500

    class SimulatedCrash(BaseException):
        pass

    def crash():
        raise SimulatedCrash

    executor.on_start = crash
    with pytest.raises(SimulatedCrash):
        node.launch(owner, recipe)
    original = node._load(owner)
    assert original["launch_requested"] and not original["launch_closed"]
    assert original["stage"] == "launching"
    reopened = NodeSupervisor(node.root, "node", executor, clock=lambda: clock[0])
    clock[0] += 100
    reopened.launch(owner, recipe)
    assert reopened._load(owner) == original
    assert len(executor.starts) == 1
