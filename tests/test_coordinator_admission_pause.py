"""Operator admission barriers preserve existing claims and scientific state."""

import os
from copy import deepcopy

import pytest
import test_scheduling_transfer as scheduling_tests

from robotactile.artifacts import write_json
from robotactile.coordinator import Coordinator
from robotactile.ledger import LeaseConflict
from robotactile.protocol import content_hash
from robotactile.results import CleanupReceipt, ConditionResult, ExecutionOwner
from robotactile.retry import RetryPolicy

plans = scheduling_tests.plans


@pytest.fixture
def coordinator(plans):
    plan, _, root = plans
    plan = deepcopy(plan)
    plan["nodes"]["other"] = {
        **plan["nodes"]["source"],
        "node_id": "other",
        "lanes": [{"gpu": 0, "gpu_uuid": "GPU-other"}],
    }
    plan["contexts"][0]["profiles"]["other"] = deepcopy(
        plan["contexts"][0]["profiles"]["source"]
    )
    control = Coordinator(root, plan)
    scheduling_tests.enroll(control)
    try:
        yield control
    finally:
        control.close()


def replace_admission(control, paused=None, **overrides):
    document = {
        "schema": "robotactile.operator-admission.v1",
        "queue_sha256": content_hash(control.plan),
        "paused_nodes": {"source": "gpu6-render-isolation"} if paused is None else paused,
        **overrides,
    }
    path = control.root / "operator-admission.json"
    write_json(path, document, replace=True)
    return path


def test_pause_blocks_selection_and_cached_candidate_claim_but_other_node_runs(coordinator):
    c = coordinator
    candidate = c.call("source", "next_job", "GPU-test")
    original_plan = content_hash(c.plan)
    original_completion = c.completion()
    replace_admission(c)
    assert c.call("source", "next_job", "GPU-test") is None
    with pytest.raises(LeaseConflict, match="operator admission paused"):
        c.call("source", "claim", candidate)
    assert c.completion() == original_completion
    other = c.call("other", "next_job", "GPU-other")
    c.call("other", "claim", other)
    assert len(c._attempts()) == 1
    assert c._attempts()[0]["binding"].host == "other"
    assert content_hash(c.plan) == original_plan
    expected = {"state": "paused", "paused_nodes": {"source": "gpu6-render-isolation"}}
    assert c.call("source", "snapshot")["operator_admission"] == expected
    assert c.status()["operator_admission"] == expected


@pytest.mark.parametrize("invalid", [False, True])
def test_existing_claim_acknowledgement_and_publication_gate_continue(coordinator, invalid):
    c = coordinator
    job = c.call("source", "next_job", "GPU-test")
    c.call("source", "claim", job)
    replace_admission(c, **({"queue_sha256": "0" * 64} if invalid else {}))
    assert c.call("source", "next_job", "GPU-test") == job
    assert c.call("source", "claim", job) is None
    c.call("source", "require_publication", job["binding"], "e" * 64)
    binding = job["binding"]
    owner = ExecutionOwner(binding.sha256, "source", "boot", "GPU-test", 1, "unit", "a" * 64)
    c.call("source", "bind_execution", binding, owner)
    assert c.call("source", "execution_owner", binding) == owner
    c.call("source", "heartbeat", binding)
    assert c.call("source", "publication_jobs") == []
    assert len(c.call("source", "attempts")) == 1
    assert c.completion()["group_states"] == {"running": 1, "pending": 2}
    receipt = CleanupReceipt(owner, 100.0, True, True, True, True, True)
    results = (ConditionResult(binding.sha256, "Clean", "completed", "success", 1, True, True, True),)
    c.call("source", "queue_publication", binding, receipt, None)
    c.call("source", "record_publication", binding, package_sha256="c" * 64,
           validator_sha256="e" * 64, results=results, failure=None)
    c.call("source", "reconcile", binding, receipt, results=results, failure=None,
           retry=RetryPolicy(max_attempts=1))
    assert c.completion()["accepted_groups"] == 1
    assert len(c._attempts()) == 1


def test_resume_preserves_original_binding_and_single_claim_across_restart(coordinator):
    c = coordinator
    job = c.call("source", "next_job", "GPU-test")
    replace_admission(c)
    with pytest.raises(LeaseConflict, match="operator admission paused"):
        c.call("source", "claim", job)
    replace_admission(c, paused={})
    assert c.call("source", "next_job", "GPU-test") == job
    c.call("source", "claim", job)
    replace_admission(c)
    c.close()
    resumed = Coordinator(c.root, c.plan)
    try:
        assert resumed.call("source", "next_job", "GPU-test") == job
        resumed.call("source", "claim", job)
        replace_admission(resumed, paused={})
        resumed.call("source", "claim", job)
        assert [a["binding"] for a in resumed._attempts()] == [job["binding"]]
        ledger = resumed.ledgers[job["binding"].key.protocol_sha256]
        assert ledger.db.execute("SELECT count(*) FROM events WHERE event='claimed'").fetchone()[0] == 1
    finally:
        resumed.close()


@pytest.mark.parametrize("damage", [
    "schema", "hash", "unknown_node", "reason", "shape", "malformed",
    "duplicate", "public", "symlink", "hardlink", "directory", "oversize", "fifo", "nested",
])
def test_bad_file_fails_closed_only_for_new_admission(coordinator, damage, tmp_path):
    c = coordinator
    job = c.call("source", "next_job", "GPU-test")
    c.call("source", "claim", job)
    candidate = c.call("other", "next_job", "GPU-other")
    path = replace_admission(c)
    if damage == "schema":
        replace_admission(c, schema="unknown")
    elif damage == "hash":
        replace_admission(c, queue_sha256="0" * 64)
    elif damage == "unknown_node":
        replace_admission(c, paused={"unknown": "maintenance"})
    elif damage == "reason":
        replace_admission(c, paused={"source": ""})
    elif damage == "shape":
        replace_admission(c, paused_nodes=[])
    elif damage == "malformed":
        path.write_text("{")
    elif damage == "duplicate":
        path.write_text('{"schema":"first","schema":"second"}')
    elif damage == "public":
        path.chmod(0o644)
    elif damage == "symlink":
        target = tmp_path / "target.json"
        path.rename(target)
        path.symlink_to(target)
    elif damage == "hardlink":
        os.link(path, tmp_path / "hardlink.json")
    elif damage == "directory":
        path.unlink()
        path.mkdir()
    elif damage == "oversize":
        path.write_bytes(b" " * 65537)
    elif damage == "fifo":
        path.unlink()
        os.mkfifo(path, 0o600)
    elif damage == "nested":
        path.write_text("[" * 2000 + "0" + "]" * 2000)
    assert c.call("other", "next_job", "GPU-other") is None
    with pytest.raises(LeaseConflict, match="operator admission paused"):
        c.call("other", "claim", candidate)
    assert c.call("source", "claim", job) is None
    c.call("source", "require_publication", job["binding"], "e" * 64)
    assert c.call("source", "snapshot")["operator_admission"]["state"] == "invalid"
    assert c.status()["operator_admission"]["state"] == "invalid"
    assert len(c._attempts()) == 1


def test_missing_file_is_open_and_removal_resumes(coordinator):
    c = coordinator
    assert c.status()["operator_admission"] == {"state": "open", "paused_nodes": {}}
    path = replace_admission(c)
    assert c.call("source", "next_job", "GPU-test") is None
    path.unlink()
    assert c.call("source", "next_job", "GPU-test") is not None


def test_foreign_owner_is_invalid(coordinator, monkeypatch):
    c = coordinator
    replace_admission(c)
    original_uid = os.geteuid()
    monkeypatch.setattr(os, "geteuid", lambda: original_uid + 1)
    assert c._operator_admission()["state"] == "invalid"
