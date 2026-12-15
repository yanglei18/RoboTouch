"""Exercise bounded control-document reads without starting control services.

Schema validators are spied or isolated here; production validation is unchanged.
"""

from pathlib import Path

import pytest

from robotactile import (
    artifacts,
    batch_service,
    coordinator,
    deployment,
    fleet,
    planning,
)


class BoundaryReached(Exception):
    """Stop before a service or transport can start."""


@pytest.fixture
def documents(tmp_path: Path) -> tuple[Path, Path, dict, dict]:
    queue = {"padding": "x" * (1024**2 + 1)}
    fleet_document = {
        "schema": "robotactile.queue-fleet.v1",
        "queue": queue,
        "nodes": [],
    }
    queue_path, fleet_path = tmp_path / "queue.json", tmp_path / "fleet.json"
    artifacts.write_json(queue_path, queue)
    artifacts.write_json(fleet_path, fleet_document)
    return queue_path, fleet_path, queue, fleet_document


def test_queue_capacity_does_not_change_ordinary_json_limit(documents: tuple) -> None:
    queue_path, fleet_path, queue, fleet_document = documents
    assert artifacts.MAX_QUEUE_DOCUMENT_BYTES == 32 * 1024**2
    for path, expected in ((queue_path, queue), (fleet_path, fleet_document)):
        assert artifacts.read_queue_document(path) == expected
        with pytest.raises(ValueError, match="byte limit"):
            artifacts.read_json(path)


def test_queue_over_limit_and_strict_json_rejections(tmp_path: Path) -> None:
    path = tmp_path / "too-large.json"
    with path.open("wb") as stream:
        stream.truncate(artifacts.MAX_QUEUE_DOCUMENT_BYTES + 1)
    with pytest.raises(ValueError, match="byte limit"):
        artifacts.read_queue_document(path)
    for invalid in ('{"a": 1, "a": 2}', '{"a": NaN}', "[]"):
        path.write_text(invalid)
        with pytest.raises(ValueError):
            artifacts.read_queue_document(path)
    alias = tmp_path / "alias.json"
    alias.symlink_to(path)
    with pytest.raises(OSError):
        artifacts.read_queue_document(alias)


def test_prepare_deployment_reads_large_fleet_and_still_validates(
    documents: tuple, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, fleet_path, _, fleet_document = documents
    config = tmp_path / "deployment.json"
    artifacts.write_json(
        config, {"schema": deployment.SCHEMA, "fleet": fleet_path.name, "nodes": {}}
    )
    seen = []
    monkeypatch.setattr(fleet, "validate_fleet", seen.append)
    assert deployment.prepare_deployment(config) == (fleet_document, [])
    assert seen == [fleet_document]


def test_fleet_config_reads_large_document_before_validator(
    documents: tuple, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, path, _, expected = documents

    def stop_at_validation(document: dict) -> None:
        assert document == expected
        raise BoundaryReached

    monkeypatch.setattr(fleet, "validate_fleet", stop_at_validation)
    with pytest.raises(BoundaryReached):
        fleet.run_fleet_config(path)


def test_queue_serve_reads_large_document_before_coordinator(
    documents: tuple, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path, _, expected, _ = documents

    def stop_at_coordinator(root: Path, plan: dict, **kwargs: object) -> None:
        assert plan == expected
        raise BoundaryReached

    monkeypatch.setattr(coordinator, "Coordinator", stop_at_coordinator)
    with pytest.raises(BoundaryReached):
        coordinator.serve_coordinator(
            path, tmp_path / "state", tmp_path / "tokens.json"
        )


def test_retained_large_plan_still_rejects_changed_identity(
    documents: tuple, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, _, queue, _ = documents
    state = tmp_path / "state"
    state.mkdir(mode=0o700)
    artifacts.write_json(state / "plan.json", queue)
    monkeypatch.setattr(coordinator.Coordinator, "_validate", lambda self: None)
    monkeypatch.setattr(
        coordinator.Coordinator, "_validate_execution_profiles", lambda self: None
    )
    monkeypatch.setattr(planning, "cohort_progress", lambda *args, **kwargs: {})
    with pytest.raises(ValueError, match="queue plan is immutable"):
        coordinator.Coordinator(state, queue | {"changed": True})


def test_batch_service_large_initial_pin_and_restart_recheck_without_launch(
    documents: tuple, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    plan_path, fleet_path, _, _ = documents
    monkeypatch.setattr(coordinator, "validate_queue", lambda document: None)
    monkeypatch.setattr(fleet, "validate_fleet", lambda document: None)
    seen = []

    def observed_read(path: Path) -> dict:
        seen.append(path)
        return artifacts.read_queue_document(path)

    def prevent_launch(*args: object, **kwargs: object) -> None:
        raise BoundaryReached

    monkeypatch.setattr(batch_service, "read_queue_document", observed_read)
    monkeypatch.setattr(batch_service.subprocess, "Popen", prevent_launch)
    with pytest.raises(BoundaryReached):
        batch_service.run_batch_service(
            plan=plan_path,
            fleet=fleet_path,
            state=tmp_path / "state",
            tokens=tmp_path / "tokens.json",
            port=28000,
        )
    # Each document is loaded, pinned, and rechecked before the launch boundary.
    assert seen.count(plan_path) == 3
    assert seen.count(fleet_path) == 3


def test_batch_service_recovery_document_retains_small_limit(
    documents: tuple, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    plan_path, fleet_path, queue, _ = documents
    recovery = tmp_path / "recovery.json"
    artifacts.write_json(recovery, queue)
    monkeypatch.setattr(coordinator, "validate_queue", lambda document: None)
    monkeypatch.setattr(fleet, "validate_fleet", lambda document: None)
    with pytest.raises(ValueError, match="byte limit"):
        batch_service.run_batch_service(
            plan=plan_path,
            fleet=fleet_path,
            state=tmp_path / "state",
            tokens=tmp_path / "tokens.json",
            port=28000,
            recovery_config=recovery,
        )
    assert not (tmp_path / "state").exists()


@pytest.mark.parametrize("payload", ["large", "oversized", "duplicate", "malformed"])
def test_batch_service_status_capacity_and_readiness(
    documents: tuple, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, payload: str
) -> None:
    plan_path, fleet_path, queue, _ = documents
    state = tmp_path / "state"
    launched = []
    clock = [100.0]
    monkeypatch.setattr(coordinator, "validate_queue", lambda document: None)
    monkeypatch.setattr(fleet, "validate_fleet", lambda document: None)
    monkeypatch.setattr(batch_service.time, "time", lambda: clock[0])

    class FakeProcess:
        pid = 123

        def __init__(self, command: list[str], **kwargs: object) -> None:
            launched.append(command[3])

        def poll(self) -> None:
            return None

        def terminate(self) -> None:
            pass

        def wait(self, **kwargs: object) -> int:
            return 0

    class FakeStop:
        def is_set(self) -> bool:
            return False

        def wait(self, delay: float) -> None:
            clock[0] += 1
            path = state / "status.json"
            if payload == "large":
                artifacts.write_json(
                    path,
                    {
                        "queue_sha256": artifacts.content_hash(queue),
                        "observed_at_unix": clock[0],
                        "endpoint": "http://127.0.0.1:28000",
                        "batch": {
                            "terminal": "supervise" in launched,
                            "successful": True,
                        },
                        "lifecycle": {"terminal_verified": True},
                        "padding": "x" * (1024**2 + 1),
                    },
                    replace=True,
                )
            elif payload == "oversized":
                with path.open("wb") as stream:
                    stream.truncate(artifacts.MAX_QUEUE_DOCUMENT_BYTES + 1)
            else:
                path.write_text('{"a": 1, "a": 2}' if payload == "duplicate" else "{")

    monkeypatch.setattr(batch_service.subprocess, "Popen", FakeProcess)
    result = batch_service.run_batch_service(
        plan=plan_path,
        fleet=fleet_path,
        state=state,
        tokens=tmp_path / "tokens.json",
        port=28000,
        readiness_timeout_s=3,
        stop_event=FakeStop(),
    )
    if payload == "large":
        assert result["outcome"] == "accepted"
        assert result["reason"] == "verified_queue_terminal"
        assert launched == ["queue-serve", "supervise"]
    else:
        assert result["reason"] == "coordinator_readiness_timeout"
        assert launched == ["queue-serve"]


@pytest.mark.parametrize(
    "payload", ["large", "oversized", "duplicate", "malformed", "wrong_fleet"]
)
def test_fleet_retained_status_capacity(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, payload: str
) -> None:
    document = {"nodes": [{"plan": {"node_id": "node-a"}}]}
    config, status = tmp_path / "fleet.json", tmp_path / "status.json"
    artifacts.write_json(config, document)
    retained_state = {"padding": "x" * (1024**2 + 1), "accepted_groups": 3}
    artifacts.write_json(
        status,
        {
            "fleet_sha256": artifacts.content_hash(document)
            if payload != "wrong_fleet"
            else "wrong",
            "nodes": {"node-a": {"state": retained_state, "received_at_unix": 42}},
        },
    )
    if payload == "oversized":
        with status.open("wb") as stream:
            stream.truncate(artifacts.MAX_QUEUE_DOCUMENT_BYTES + 1)
    elif payload in {"duplicate", "malformed"}:
        status.write_text('{"a": 1, "a": 2}' if payload == "duplicate" else "{")
    monkeypatch.setattr(fleet, "validate_fleet", lambda document: None)

    def observe_restored(document: dict, protocol: object, rows: dict) -> dict:
        assert rows["node-a"] == {
            "state": retained_state,
            "received_at_unix": 42,
            "status": "unknown",
            "reason": "awaiting_fresh_observation",
        }
        raise BoundaryReached

    monkeypatch.setattr(fleet, "_fleet_status", observe_restored)
    with pytest.raises(BoundaryReached if payload == "large" else ValueError):
        fleet.run_fleet_config(config, status_path=status)
