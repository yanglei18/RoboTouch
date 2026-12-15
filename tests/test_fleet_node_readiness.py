"""Readiness identifies the current owner without altering controller locks."""

import time
from types import SimpleNamespace

import pytest

from robotactile import fleet


@pytest.fixture
def node(tmp_path, monkeypatch):
    source = tmp_path / "node"
    source.mkdir(mode=0o700)
    launch = source / ".fleet-launcher"
    launch.mkdir(mode=0o700)
    plan_path = tmp_path / "plan.json"
    plan = {"controller_state": str(source)}
    fleet.write_json(plan_path, plan)
    args = SimpleNamespace(node_plan=plan_path, plan_sha256=fleet.content_hash(plan),
                           runtime=None, runtime_sha256=None, control_dir=None)
    record = {"pid": 123, "process_identity": {"start": "current"},
              "started_at_unix": time.time() - 100,
              "descriptor": {"plan_sha256": args.plan_sha256,
                             "plan_path": str(plan_path), "runtime": None,
                             "runtime_sha256": None, "control_dir": None}}
    fleet.write_json(launch / "controller.json", record)
    monkeypatch.setattr(fleet, "_process_identity", lambda pid: record["process_identity"])
    monkeypatch.setattr(fleet, "_launch_controller",
                        lambda *a: pytest.fail("must not duplicate owner"))
    return args, record, source, launch


@pytest.mark.parametrize("pid,age,state", [(999, 60, "starting"),
                                         (123, 200, "starting"),
                                         (123, 60, "unknown")])
def test_only_current_owner_status_counts_as_published(node, pid, age, state):
    args, record, source, _ = node
    fleet.write_json(source / "status.json", {
        "controller": {"pid": pid, "state": "running"},
        "observed_at_unix": time.time() - age,
    })
    reply = fleet.observe_node(args, wait_s=0)
    assert reply["state"] == state
    assert "existing node controller has no fresh status" in reply["reason"]
    assert "lock" not in reply["reason"]
    assert ("owner_alive" in reply) == (state == "unknown")


def test_actual_launcher_lock_conflict_is_reported(node):
    args, record, _, launch = node
    with fleet._private_lock(launch / "launcher.lock"):
        reply = fleet.observe_node(args, wait_s=0)
    assert reply["state"] == "starting"
    assert "launcher lock" in reply["reason"]


def test_actual_source_lock_conflict_is_reported(node, monkeypatch):
    args, record, source, _ = node
    monkeypatch.setattr(fleet, "_process_identity", lambda pid: None)
    with fleet._private_lock(source / "controller.lock"):
        reply = fleet.observe_node(args, wait_s=0)
    assert reply["state"] == "unknown"
    assert "source lock" in reply["reason"]
