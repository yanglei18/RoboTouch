"""Missing-source publication for a real never-launched supervisor lifecycle."""
from dataclasses import asdict, replace
from types import SimpleNamespace

import pytest

from robotactile.controller import BatchController, Job
from robotactile.linux_executor import GPUState, Limits
from robotactile.protocol import GroupKey, content_hash
from robotactile.results import ExecutionBinding
from robotactile.supervisor import NodeSupervisor


class NeverStartedExecutor:
    limits = Limits(21600, 900, 20, 30, 45, 20)

    def boot_id(self):
        return "boot"

    def machine_id(self):
        return "machine"

    def probe(self, uuid):
        return GPUState(True, True)

    def __getattr__(self, name):
        raise AssertionError(f"unlaunched execution must not call executor.{name}")


@pytest.fixture
def case(tmp_path):
    control = BatchController.__new__(BatchController)
    control.exchange_dir = tmp_path / "exchange"
    source = control.exchange_dir / "staging" / content_hash("attempt")
    binding = ExecutionBinding(
        GroupKey("a" * 64, "model", "task", 1), "attempt", "node", 0,
        "/usr/bin/python3", str(source / "output"), "a" * 64, "b" * 64, "c" * 64,
    )
    job = Job(binding, "GPU-0", "fixture:factory", "d" * 64)
    node = NodeSupervisor(tmp_path / "node", "node", NeverStartedExecutor(), clock=lambda: 100.0)
    owner = node.prepare(binding, job.gpu_uuid)
    node.begin_cleanup(owner, reason="user_scheduler_maintenance_20261011")
    receipt = node.tick(owner)
    assert receipt.verified
    record = next(r for r in node.snapshot()["executions"] if r["owner"] == asdict(owner))
    queued, reconciled = [], []
    ledger = SimpleNamespace(queue_publication=lambda *args: queued.append(args),
                             reconcile=lambda *args: reconciled.append(args))
    return SimpleNamespace(control=control, source=source, job=job, node=node, receipt=receipt,
                           record=record, ledger=ledger, queued=queued, reconciled=reconciled)


def test_real_prepared_cleanup_missing_workspace_publishes_none(case):
    assert case.record["stage"] == "prepared" and case.record["sequence"] == -1
    assert case.record["launch_requested"] is False and case.record["launch_closed"] is True
    case.control._record_cleanup(case.ledger, case.node, case.job, case.receipt)
    assert case.queued == [(case.job.binding, case.receipt, None)]
    assert not case.source.exists() and not case.reconciled


@pytest.mark.parametrize("changes", [
    {"launch_requested": True}, {"launch_requested": 0}, {"launch_requested": None},
    {"launch_closed": False}, {"launch_closed": 1}, {"stage": "running"},
    {"sequence": 0}, {"sequence": -1.0}, {"binding": {}},
])
def test_uncertain_or_started_record_keeps_source(case, changes):
    record = {**case.record, **changes}
    node = SimpleNamespace(boot_id=case.node.boot_id, snapshot=lambda **_: {"executions": [record]})
    case.control._record_cleanup(case.ledger, node, case.job, case.receipt)
    assert case.queued[-1][2] == case.source


@pytest.mark.parametrize("kind", ["directory", "file", "dangling_symlink"])
def test_existing_source_never_discarded(case, kind):
    case.source.parent.mkdir(parents=True)
    if kind == "directory":
        case.source.mkdir()
    elif kind == "file":
        case.source.write_text("original evidence")
    else:
        case.source.symlink_to(case.source.parent / "missing-target")
    case.control._record_cleanup(case.ledger, case.node, case.job, case.receipt)
    assert case.queued[-1][2] == case.source


def test_foreign_receipt_binding_keeps_source(case):
    owner = replace(case.receipt.owner, binding_sha256="e" * 64)
    receipt = replace(case.receipt, owner=owner)
    record = {**case.record, "owner": asdict(owner)}
    node = SimpleNamespace(boot_id=case.node.boot_id, snapshot=lambda **_: {"executions": [record]})
    case.control._record_cleanup(case.ledger, node, case.job, receipt)
    assert case.queued[-1][2] == case.source


def test_foreign_owner_has_no_publication(case):
    node = SimpleNamespace(boot_id=case.node.boot_id, snapshot=lambda **_: {"executions": []})
    with pytest.raises(StopIteration):
        case.control._record_cleanup(case.ledger, node, case.job, case.receipt)
    assert not case.queued


def test_unverified_cleanup_reconciles_only(case):
    receipt = replace(case.receipt, gpu_clients_absent=False)
    case.control._record_cleanup(case.ledger, None, case.job, receipt)
    assert case.reconciled == [(case.job.binding, receipt)] and not case.queued


def test_retired_boot_missing_source_behavior_preserved(case):
    record = {**case.record, "retired_boot": case.node.boot_id, "launch_requested": True,
              "stage": "running", "sequence": 10}
    node = SimpleNamespace(boot_id=case.node.boot_id, snapshot=lambda **_: {"executions": [record]})
    case.control._record_cleanup(case.ledger, node, case.job, case.receipt)
    assert case.queued[-1][2] is None


def test_cleanup_reads_only_original_binding(case, monkeypatch):
    original = case.node.snapshot
    calls = []

    def snapshot(**kwargs):
        calls.append(kwargs)
        return original(**kwargs)

    monkeypatch.setattr(case.node, "snapshot", snapshot)
    case.control._record_cleanup(case.ledger, case.node, case.job, case.receipt)
    assert calls == [{"bindings": (case.job.binding.sha256,)}]
    assert case.queued == [(case.job.binding, case.receipt, None)]
