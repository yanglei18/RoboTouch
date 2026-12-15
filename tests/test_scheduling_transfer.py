"""Real SQLite/Coordinator transfer tests; no workers, transport or GPU runtime."""

import json
import sqlite3
import threading
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from dataclasses import asdict
from pathlib import Path

import pytest

from robotactile.control_state import _lock
from robotactile.coordinator import Coordinator
from robotactile.ledger import LeaseConflict
from robotactile.protocol import FrozenProtocol, content_hash
from robotactile.scheduling_transfer import (
    reserve_transfer,
    transfer_offline,
    validate_target,
    verify_transfer,
)


@pytest.fixture
def plans(tmp_path: Path) -> tuple[dict, dict, Path]:
    protocol = FrozenProtocol.from_dict(
        {
            "schema": "robotactile.protocol.v1",
            "id": "transfer-test",
            "evidence_tier": "synthetic",
            "models": ["n0_twam"],
            "tasks": ["test"],
            "seeds": [1, 2, 3],
            "conditions": {
                "Clean": {
                    "unsupported_models": [],
                    "require_input_receipt": False,
                    "require_exposure": False,
                    "input_receipt_level": "policy_boundary",
                }
            },
            "acceptance": {
                "id": "complete-artifacts-v1",
                "model_terminals": ["success"],
                "min_observations": 1,
            },
            "semantics": {"frozen": True},
        }
    )
    node = {
        "node_id": "source",
        "controller_state": str(tmp_path / "controller"),
        "exchange_dir": str(tmp_path / "exchange"),
        "lanes": [{"gpu": 0, "gpu_uuid": "GPU-test"}],
        "limits": {
            k: 30
            for k in [
                "runtime_s",
                "progress_s",
                "close_grace_s",
                "stop_s",
                "probe_s",
                "command_s",
            ]
        },
        "storage_budget": {
            "max_store_bytes": 1000,
            "max_pending_attempts": 3,
            "min_free_bytes": 0,
        },
        "retry": {"max_attempts": 1, "base_delay_s": 0, "retryable_codes": []},
        "poll_s": 1,
        "max_files": 100,
        "max_bytes": 1000,
    }
    profile = {
        "factory": "test:factory",
        "factory_sha256": "a" * 64,
        "binding_defaults": {
            "runner_path": "/usr/bin/python3",
            "source_sha256": "b" * 64,
            "environment_sha256": "c" * 64,
            "adapter_sha256": "d" * 64,
        },
    }
    source = {
        "schema": "robotactile.queue-plan.v1",
        "lineage": "source",
        "nodes": {"source": node},
        "contexts": [{"protocol": protocol.document, "profiles": {"source": profile}}],
        "groups": [
            {"key": asdict(k), "attempt_id": f"attempt-{k.seed}"}
            for k in protocol.group_keys()
        ],
    }
    root = tmp_path / "source-state"
    target = deepcopy(source)
    target["lineage"] = "target"
    target["groups"] = target["groups"][:1]
    target["nodes"] = {
        "target": {
            **node,
            "node_id": "target",
            "controller_state": str(tmp_path / "target-controller"),
            "exchange_dir": str(tmp_path / "target-exchange"),
            "lanes": [{"gpu": 0, "gpu_uuid": "GPU-target"}],
        }
    }
    target["contexts"][0]["profiles"] = {"target": deepcopy(profile)}
    target["scheduling_transfer"] = {
        "source_state": str(root),
        "source_queue_sha256": content_hash(source),
        "transfer_id": "transfer-1",
        "target_state": str(tmp_path / "target-state"),
    }
    return source, target, root


def enroll(coordinator: Coordinator) -> None:
    for node in coordinator.nodes:
        coordinator.call(
            node,
            "enroll",
            {"queue_sha256": content_hash(coordinator.plan), "sources": []},
        )


def test_stale_claim_rejected_and_restart_retains_authority(plans) -> None:
    source, target, root = plans
    c = Coordinator(root, source)
    enroll(c)
    stale = c.call("source", "next_job", "GPU-test")
    receipt = reserve_transfer(c, target)
    assert reserve_transfer(c, target) == receipt
    with pytest.raises(LeaseConflict, match="transferred"):
        c.call("source", "claim", stale)
    assert c.call("source", "next_job", "GPU-test")["binding"].key.seed == 2
    assert c.completion()["group_states"] == {"transferred": 1, "pending": 2}
    assert c.completion()["accepted_groups"] == 0
    c.close()
    c = Coordinator(root, source)
    try:
        assert c.call("source", "next_job", "GPU-test")["binding"].key.seed == 2
        assert verify_transfer(target) == receipt
    finally:
        c.close()
    assert transfer_offline(target) == receipt


def test_source_and_service_locks_reject_offline_transfer(plans) -> None:
    source, target, root = plans
    c = Coordinator(root, source)
    try:
        with pytest.raises(BlockingIOError):
            transfer_offline(target)
    finally:
        c.close()
    with _lock(root / "batch-service.lock"), pytest.raises(BlockingIOError):
        transfer_offline(target)
    transfer_offline(target)


def test_claimed_group_cannot_transfer_and_existing_owner_unchanged(plans) -> None:
    source, target, root = plans
    c = Coordinator(root, source)
    try:
        enroll(c)
        job = c.call("source", "next_job", "GPU-test")
        c.call("source", "claim", job)
        before = c._attempts()
        with pytest.raises(ValueError, match="never-claimed"):
            reserve_transfer(c, target)
        other = deepcopy(target)
        other["groups"] = [source["groups"][1]]
        reserve_transfer(c, other)
        assert c._attempts() == before
        assert c.call("source", "next_job", "GPU-test") == job
        c.call("source", "claim", job)  # Original acknowledgement remains valid.
    finally:
        c.close()


def test_claim_transfer_race_has_one_winner(plans) -> None:
    source, target, root = plans
    c = Coordinator(root, source)
    try:
        enroll(c)
        job = c.call("source", "next_job", "GPU-test")
        barrier = threading.Barrier(2)

        def claim():
            barrier.wait()
            try:
                c.call("source", "claim", job)
                return "claimed"
            except LeaseConflict:
                return "denied"

        def transfer():
            barrier.wait()
            try:
                reserve_transfer(c, target)
                return "transferred"
            except ValueError:
                return "denied"

        with ThreadPoolExecutor(max_workers=2) as pool:
            first, second = pool.submit(claim), pool.submit(transfer)
            outcomes = {first.result(), second.result()}
        assert outcomes in ({"claimed", "denied"}, {"transferred", "denied"})
    finally:
        c.close()


def test_target_binding_tampering_source_loss_and_original_attempt(plans) -> None:
    source, target, root = plans
    c = Coordinator(root, source)
    c.close()
    receipt = transfer_offline(target)
    target_root = Path(target["scheduling_transfer"]["target_state"])
    with pytest.raises(ValueError, match="state differs"):
        Coordinator(root.parent / "duplicate-target", target)
    t = Coordinator(target_root, target)
    try:
        enroll(t)
        job = t.call("target", "next_job", "GPU-target")
        assert job["binding"].attempt_id == source["groups"][0]["attempt_id"]
        with sqlite3.connect(root / "ledger.sqlite") as db:
            db.execute("DELETE FROM scheduling_transfers")
        with pytest.raises(ValueError, match="no durable"):
            t.call("target", "claim", job)
        assert t._attempts() == []
        with sqlite3.connect(root / "ledger.sqlite") as db:
            db.execute(
                "INSERT INTO scheduling_transfers VALUES (?,?)",
                (receipt["transfer_id"], json.dumps(receipt)),
            )
        t.call("target", "claim", job)
    finally:
        t.close()
    for field, value in [("lineage", "foreign"), ("groups", source["groups"][:2])]:
        changed = deepcopy(target)
        changed[field] = value
        with pytest.raises(ValueError, match="differs"):
            verify_transfer(changed)
    with pytest.raises(ValueError, match="another target"):
        changed = deepcopy(target)
        changed["lineage"] = "another"
        transfer_offline(changed)


def test_science_and_factory_changes_rejected(plans) -> None:
    source, target, _ = plans
    changed = deepcopy(target)
    changed["contexts"][0]["profiles"]["target"]["binding_defaults"][
        "adapter_sha256"
    ] = "e" * 64
    with pytest.raises(ValueError, match="scientific binding"):
        validate_target(source, changed)
    changed = deepcopy(target)
    changed["contexts"][0]["added_scientific_contract"] = True
    with pytest.raises(ValueError, match="scientific context"):
        validate_target(source, changed)
    changed = deepcopy(target)
    changed["contexts"][0]["profiles"]["target"]["binding_defaults"][
        "environment_sha256"
    ] = "f" * 64
    validate_target(source, changed)


def test_reservation_cannot_be_rebound_and_failed_batch_is_atomic(plans) -> None:
    source, target, root = plans
    c = Coordinator(root, source)
    try:
        enroll(c)
        job = c.call("source", "next_job", "GPU-test")
        c.call("source", "claim", job)
        invalid = deepcopy(target)
        invalid["groups"] = source["groups"][:2]
        with pytest.raises(ValueError, match="never-claimed"):
            reserve_transfer(c, invalid)
        assert c._transferred_keys() == set()
        valid = deepcopy(target)
        valid["groups"] = [source["groups"][1]]
        reserve_transfer(c, valid)
        rebound = deepcopy(valid)
        rebound["scheduling_transfer"]["transfer_id"] = "different-id"
        rebound["lineage"] = "different-lineage"
        with pytest.raises(ValueError, match="never-transferred"):
            reserve_transfer(c, rebound)
        assert len(c.call("source", "missing")) == 2
        assert len(c.status()["scheduling_transfers"]) == 1
    finally:
        c.close()


def test_target_requires_readable_source_authority(plans) -> None:
    source, target, root = plans
    c = Coordinator(root, source)
    c.close()
    transfer_offline(target)
    missing = root / "ledger-retained.sqlite"
    (root / "ledger.sqlite").rename(missing)
    try:
        with pytest.raises(sqlite3.OperationalError):
            Coordinator(Path(target["scheduling_transfer"]["target_state"]), target)
    finally:
        missing.rename(root / "ledger.sqlite")


@pytest.mark.parametrize("field", ["source_sha256", "adapter_sha256", "factory_sha256"])
def test_target_cannot_override_receipt_binding_with_execution_profiles(
    plans, field
) -> None:
    source, target, root = plans
    c = Coordinator(root, source)
    c.close()
    transfer_offline(target)
    identity = target["groups"][0]["key"]["protocol_sha256"]
    overlay = (
        {field: "e" * 64}
        if field == "factory_sha256"
        else {"binding_defaults": {field: "e" * 64}}
    )
    with pytest.raises(ValueError, match="forbids unbound"):
        Coordinator(
            Path(target["scheduling_transfer"]["target_state"]),
            target,
            execution_profiles={identity: {"target": overlay}},
        )
