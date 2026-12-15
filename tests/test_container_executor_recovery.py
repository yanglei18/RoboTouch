"""Recovery through the existing probe lifecycle, without experiment retries."""

import json
from dataclasses import asdict
from pathlib import Path

import pytest

from robotactile import container_executor as module
from robotactile._container_guardian import write_json
from robotactile.container_executor import ContainerExecutor
from robotactile.linux_executor import ExecutorUnavailable, Limits, Recipe
from robotactile.protocol import content_hash
from robotactile.results import ExecutionOwner

GPU = "GPU-12345678-1234-1234-1234-123456789abc"


@pytest.fixture
def executor(tmp_path, monkeypatch):
    monkeypatch.setattr(ContainerExecutor, "_environment_check", staticmethod(lambda: None))
    monkeypatch.setattr(ContainerExecutor, "boot_id", staticmethod(lambda: "boot"))
    monkeypatch.setattr(ContainerExecutor, "machine_id", staticmethod(lambda: "machine"))
    return ContainerExecutor(Limits(runtime_s=60, progress_s=30, close_grace_s=2,
                                    stop_s=2, probe_s=2, command_s=1),
                             state_dir=tmp_path / "executor", probe_python="/usr/bin/python3")


def record(executor, owner, *, code=0, terminal=True, failure=None):
    root = executor._directory(owner)
    root.mkdir(mode=0o700)
    write_json(root / "manifest.json", {
        "owner": asdict(owner), "owner_sha256": owner.sha256,
        "machine_id": "machine", "invocation_id": owner.unit_name,
    })
    status = {
        "owner_sha256": owner.sha256, "invocation_id": owner.unit_name,
        "stage": "reaped" if terminal else "starting", "terminal": terminal,
        "children_reaped": terminal, "exit_code": code if terminal else None,
        "guardian_pid": 999999, "guardian_starttime": 42,
        "worker_spawned": failure is None,
    }
    if failure:
        status["failure"] = failure
    write_json(root / "status.json", status)
    write_json(root / "worker.log", {
        "gpu_uuid": GPU, "clients_absent": True, "healthy": True,
    })
    return root


def test_closed_prefork_probe_failure_recovers_via_ordinary_probe(executor, monkeypatch):
    calls = []

    def start(owner, recipe, **kwargs):
        calls.append(owner)
        assert owner.node_id == "container-probe"
        failure = {"phase": "preparing", "stage": "graphics", "type": "ValueError"} if len(calls) == 1 else None
        record(executor, owner, code=70 if failure else 0, failure=failure)
        return executor.inspect(owner)

    monkeypatch.setattr(executor, "start", start)
    failed = executor.probe(GPU)
    assert failed.clients_absent is None  # Reaped is not evidence of GPU health.
    assert "verified reap" in failed.error
    assert "phase=preparing" in failed.error
    failed_root = executor._directory(calls[0])
    original = (failed_root / "status.json").read_bytes()
    recovered = executor.probe(GPU)
    assert recovered.available
    assert recovered.source == "functional_exit_passive"
    assert len(calls) == 3  # One failure, one functional and one passive probe.
    assert len({owner.sha256 for owner in calls}) == 3
    assert (failed_root / "status.json").read_bytes() == original


def test_unknown_legacy_guardian_never_relaunches_or_claims_empty(executor, monkeypatch):
    owner = ExecutionOwner("a" * 64, "container-probe", "boot", GPU, 1, "probe-legacy", executor.limits.sha256)
    root = record(executor, owner, terminal=False)
    write_json(executor.root / ("probe-" + content_hash(GPU) + ".json"), asdict(owner))
    original = (root / "status.json").read_bytes()

    def gone(pid):
        raise ProcessLookupError(pid)

    monkeypatch.setattr(module, "process_identity", gone)
    monkeypatch.setattr(executor, "start", lambda *a, **kw: pytest.fail("unknown owner must not relaunch"))
    result = executor.probe(GPU)
    assert result.clients_absent is None and result.healthy is None
    assert "descendants are unconfirmed" in result.error
    assert (root / "status.json").read_bytes() == original


@pytest.mark.parametrize("damage", ["children_reaped", "stage", "exit_code", "owner_sha256", "invocation_id"])
def test_incomplete_terminal_evidence_is_not_recovery(executor, monkeypatch, damage):
    owner = ExecutionOwner("a" * 64, "container-probe", "boot", GPU, 1, "probe-closed", executor.limits.sha256)
    root = record(executor, owner, code=70)
    status = json.loads((root / "status.json").read_text())
    status[damage] = {"children_reaped": False, "stage": "starting", "exit_code": None,
                      "owner_sha256": "b" * 64, "invocation_id": "other"}[damage]
    write_json(root / "status.json", status)
    monkeypatch.setattr(module, "process_identity", lambda pid: (_ for _ in ()).throw(ProcessLookupError(pid)))
    with pytest.raises(ExecutorUnavailable):
        executor.inspect(owner)


@pytest.mark.parametrize("stage", ["guardian_log", "guardian_spawn"])
def test_known_pre_guardian_oserror_is_terminal_without_relaunch(executor, monkeypatch, stage):
    owner = ExecutionOwner("a" * 64, "11673", "boot", GPU, 1, "worker-fixture", executor.limits.sha256)
    recipe = Recipe(("/fixture/python",), "/", None)
    original_open = Path.open
    calls = []

    def open_file(path, *args, **kwargs):
        if path.name == "guardian.log" and stage == "guardian_log":
            raise PermissionError("fixture guardian log denied")
        return original_open(path, *args, **kwargs)

    def spawn(*args, **kwargs):
        calls.append(1)
        raise FileNotFoundError("fixture guardian exec missing")

    monkeypatch.setattr(Path, "open", open_file)
    monkeypatch.setattr(module.subprocess, "Popen", spawn)
    state = executor.start(owner, recipe)
    root = executor._directory(owner)
    status = json.loads((root / "status.json").read_text())
    assert state.stopped and state.descendants_empty and not state.pending
    assert state.exit_code == 70
    assert status["guardian_spawned"] is False and status["worker_spawned"] is False
    assert status["failure"]["phase"] == "preparing"
    assert status["failure"]["stage"] == stage
    assert status["failure"]["type"] == ("PermissionError" if stage == "guardian_log" else "FileNotFoundError")
    before = (root / "status.json").read_bytes()
    assert executor.start(owner, recipe) == state
    assert (root / "status.json").read_bytes() == before
    assert len(calls) == (0 if stage == "guardian_log" else 1)


def test_spawned_guardian_without_ack_remains_unknown(executor, monkeypatch):
    owner = ExecutionOwner("a" * 64, "11673", "boot", GPU, 1, "worker-unknown", executor.limits.sha256)
    recipe = Recipe(("/fixture/python",), "/", None)
    calls = []

    class ExitedGuardian:
        def poll(self):
            return 1

    def spawn(*args, **kwargs):
        calls.append(1)
        return ExitedGuardian()

    monkeypatch.setattr(module.subprocess, "Popen", spawn)
    with pytest.raises(ExecutorUnavailable, match="acknowledgement unavailable"):
        executor.start(owner, recipe)
    assert not (executor._directory(owner) / "status.json").exists()
    with pytest.raises(ExecutorUnavailable, match="acknowledgement missing"):
        executor.start(owner, recipe)
    assert len(calls) == 1


def test_real_popen_exec_oserror_has_no_running_child(executor, monkeypatch):
    owner = ExecutionOwner("a" * 64, "11673", "boot", GPU, 1, "worker-real-exec-failure", executor.limits.sha256)
    monkeypatch.setattr(module.sys, "executable", "/fixture/nonexistent-guardian-python")
    state = executor.start(owner, Recipe(("/fixture/python",), "/", None))
    assert state.stopped and state.descendants_empty and state.exit_code == 70
    status = json.loads((executor._directory(owner) / "status.json").read_text())
    assert status["failure"]["stage"] == "guardian_spawn"
    assert status["failure"]["type"] == "FileNotFoundError"
    assert not executor._children


def test_log_close_oserror_after_spawn_is_not_empty_terminal(executor, monkeypatch):
    owner = ExecutionOwner("a" * 64, "11673", "boot", GPU, 1, "worker-log-close", executor.limits.sha256)
    original_open = Path.open

    class BrokenClose:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            raise OSError("fixture log close failed after spawn")

    class LiveGuardian:
        def poll(self):
            return None

    process = LiveGuardian()

    def open_file(path, *args, **kwargs):
        return BrokenClose() if path.name == "guardian.log" else original_open(path, *args, **kwargs)

    monkeypatch.setattr(Path, "open", open_file)
    monkeypatch.setattr(module.subprocess, "Popen", lambda *a, **kw: process)
    with pytest.raises(ExecutorUnavailable, match="launch completion unknown"):
        executor.start(owner, Recipe(("/fixture/python",), "/", None))
    assert executor._children[owner.sha256] is process
    assert not (executor._directory(owner) / "status.json").exists()


def test_pre_spawn_failure_without_durable_status_stays_unknown(executor, monkeypatch):
    owner = ExecutionOwner("a" * 64, "11673", "boot", GPU, 1, "worker-no-storage", executor.limits.sha256)
    recipe = Recipe(("/fixture/python",), "/", None)
    original_write = module.write_json
    calls = []

    def write(path, value):
        if path.name == "status.json":
            raise OSError("fixture no durable terminal storage")
        return original_write(path, value)

    def spawn(*args, **kwargs):
        calls.append(1)
        raise FileNotFoundError("fixture guardian missing")

    monkeypatch.setattr(module, "write_json", write)
    monkeypatch.setattr(module.subprocess, "Popen", spawn)
    with pytest.raises(OSError, match="durable terminal storage"):
        executor.start(owner, recipe)
    with pytest.raises(ExecutorUnavailable, match="acknowledgement missing"):
        executor.start(owner, recipe)
    assert len(calls) == 1
