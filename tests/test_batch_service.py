"""CPU-only readiness windows with fake controls and a deterministic clock."""

from pathlib import Path

import pytest

from robotactile import artifacts, batch_service, coordinator, fleet


@pytest.mark.parametrize("timeline,expected_reason,expected_launches", [
    ([(36000, "healthy"), (36001, "missing"), (36002, "terminal")],
     "verified_queue_terminal", ["queue-serve", "supervise"]),
    ([(1, "healthy"), (36000, "missing"), (36060, "missing"),
      (36120, "missing"), (36121, "missing")],
     "coordinator_readiness_timeout", ["queue-serve", "supervise"]),
    ([(1, "healthy"), (10000, "missing"), (10060, "healthy"),
      (20000, "missing"), (20120, "terminal")],
     "verified_queue_terminal", ["queue-serve", "supervise"]),
    ([(120, "missing"), (121, "missing")],
     "coordinator_readiness_timeout", ["queue-serve"]),
    ([(36000, "healthy"), (36001, "wrong_queue"), (36002, "terminal")],
     "verified_queue_terminal", ["queue-serve", "supervise"]),
])
def test_readiness_requires_continuous_unacceptable_reports(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, timeline: list,
    expected_reason: str, expected_launches: list[str],
) -> None:
    queue = {"fixture": "no scientific runs"}
    fleet_document = {"schema": "robotactile.queue-fleet.v1", "queue": queue, "nodes": []}
    plan_path, fleet_path = tmp_path / "queue.json", tmp_path / "fleet.json"
    artifacts.write_json(plan_path, queue)
    artifacts.write_json(fleet_path, fleet_document)
    state = tmp_path / "state"
    clock, status_kind, launched = [0.0], ["missing"], []
    pending = iter(timeline)
    monkeypatch.setattr(coordinator, "validate_queue", lambda document: None)
    monkeypatch.setattr(fleet, "validate_fleet", lambda document: None)
    monkeypatch.setattr(batch_service.time, "time", lambda: clock[0])
    monkeypatch.setattr(batch_service.time, "monotonic", lambda: clock[0])

    def read_status(path: Path, **kwargs: object) -> dict:
        if path != state / "status.json":
            return artifacts.read_json(path, **kwargs)
        if status_kind[0] == "missing":
            raise FileNotFoundError("bounded transient status read gap")
        return {"queue_sha256": "wrong" if status_kind[0] == "wrong_queue" else artifacts.content_hash(queue),
                "observed_at_unix": clock[0], "endpoint": "http://127.0.0.1:28000",
                "batch": {"terminal": status_kind[0] == "terminal", "successful": True},
                "lifecycle": {"terminal_verified": True}}

    class FakeProcess:
        def __init__(self, command: list[str], **kwargs: object) -> None:
            self.pid = 100 + len(launched)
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
            try:
                clock[0], status_kind[0] = next(pending)
            except StopIteration as exc:
                raise AssertionError("service failed to finish at the expected readiness boundary") from exc

    monkeypatch.setattr(batch_service, "read_json", read_status)
    monkeypatch.setattr(batch_service.subprocess, "Popen", FakeProcess)
    result = batch_service.run_batch_service(
        plan=plan_path, fleet=fleet_path, state=state, tokens=tmp_path / "tokens.json",
        port=28000, stop_event=FakeStop(),
    )
    assert result["reason"] == expected_reason
    assert launched == expected_launches
    assert result["restart_counts"] == {"coordinator": 0, "fleet": 0}
