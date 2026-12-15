"""Own two local control processes without adding scientific scheduling state."""

from __future__ import annotations

import math
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

from robotouch.artifacts import (
    MAX_QUEUE_DOCUMENT_BYTES,
    content_hash,
    read_json,
    read_queue_document,
    write_json,
)
from robotouch.control_state import _lock, _private


def run_batch_service(
    *,
    plan: Path,
    fleet: Path,
    state: Path,
    tokens: Path,
    port: int,
    fleet_status: Path | None = None,
    recovery_config: Path | None = None,
    historical_sources: tuple[Path, ...] = (),
    max_restarts: int = 8,
    base_delay_s: float = 2,
    poll_s: float = 1,
    readiness_timeout_s: float = 120,
    stop_event: threading.Event | None = None,
) -> dict:
    """Restart original controls only; Ledger remains the execution authority.

    Restart budgets are cumulative per invocation. Exit 2 (CLI configuration
    rejection) stops immediately; other exits have a finite exponential budget.
    Existing remote owners remain under the original fleet/controller contracts.
    """
    from robotouch.coordinator import validate_queue
    from robotouch.fleet import validate_fleet

    if type(port) is not int or not 1 <= port <= 65535:
        raise ValueError("batch service requires a fixed loopback coordinator port")
    if type(max_restarts) is not int or not 0 <= max_restarts <= 100:
        raise ValueError("max_restarts must be in 0..100")
    for value in (base_delay_s, poll_s, readiness_timeout_s):
        if type(value) not in (int, float) or not math.isfinite(value) or value <= 0:
            raise ValueError("positive finite service delays required")
    plan, fleet, state, tokens = (p.resolve() for p in (plan, fleet, state, tokens))
    if (state / "writer-migrated.json").exists():
        raise ValueError("central writer migrated; this state is a read-only archive")
    fleet_status = (fleet_status or state / "fleet-status.json").resolve()
    recovery_config = recovery_config.resolve() if recovery_config else None
    historical_sources = tuple(p.resolve() for p in historical_sources)
    queue_document, fleet_document = (
        read_queue_document(plan),
        read_queue_document(fleet),
    )
    validate_queue(queue_document)
    validate_fleet(fleet_document)
    if (
        fleet_document.get("schema") != "robotactile.queue-fleet.v1"
        or fleet_document.get("queue") != queue_document
    ):
        raise ValueError("batch service requires the exact original Queue fleet")
    if any(
        node.get("coordinator_local_port", port) != port
        for node in fleet_document["nodes"]
    ):
        raise ValueError("fixed port must match every declared coordinator forward")
    protected = {plan, fleet, tokens, *historical_sources}
    if recovery_config:
        protected.add(recovery_config)
    service_status = state / "batch-service-status.json"
    queue_status = state / "status.json"
    if fleet_status in protected | {service_status, queue_status} or protected & {
        service_status,
        queue_status,
        state / "batch-service.lock",
    }:
        raise ValueError("fleet status must not overwrite inputs or service status")

    def protected_document(path: Path) -> dict:
        return read_queue_document(path) if path in {plan, fleet} else read_json(path)

    pins = {str(p): content_hash(protected_document(p)) for p in protected - {tokens}}
    queue_hash = content_hash(queue_document)
    stop = stop_event or threading.Event()
    controls: dict[str, subprocess.Popen] = {}
    logs = {}
    starts: dict[str, float] = {}
    coordinator_unready_since: float | None = None
    coordinator_ready = False
    readiness = "starting"
    cleanup_errors: list[dict] = []
    service_error: str | None = None
    counts = {"coordinator": 0, "fleet": 0}
    next_start = {"coordinator": 0.0, "fleet": 0.0}
    old_handlers = {}
    outcome = "interrupted"
    reason = "service_stop_requested"
    # The parent and both children must match the exact CLI in the launch receipt.
    entry = getattr(sys.modules.get("__main__"), "__spec__", None)
    cli = "robotactile.cli" if getattr(entry, "name", None) == "robotactile.cli" else "robotouch.cli"
    commands = {
        "coordinator": [
            sys.executable,
            "-m",
            cli,
            "queue-serve",
            "--plan",
            str(plan),
            "--state",
            str(state),
            "--tokens",
            str(tokens),
            "--port",
            str(port),
            "--fleet",
            str(fleet),
        ],
        "fleet": [
            sys.executable,
            "-m",
            cli,
            "supervise",
            "--fleet",
            "--config",
            str(fleet),
            "--status",
            str(fleet_status),
        ],
    }
    if recovery_config:
        commands["coordinator"] += ["--recovery-config", str(recovery_config)]
    for source in historical_sources:
        commands["coordinator"] += ["--historical-source", str(source)]

    def snapshot() -> dict:
        return {
            "schema": "robotactile.batch-service-status.v1",
            "queue_sha256": queue_hash,
            "fleet_path": str(fleet),
            "fleet_sha256": content_hash(fleet_document),
            "observed_at_unix": time.time(),
            "outcome": outcome,
            "reason": reason,
            "readiness": readiness,
            "coordinator_ready": coordinator_ready,
            "service_error": service_error,
            "cleanup_errors": list(cleanup_errors),
            "restart_counts": dict(counts),
            "controls": {
                name: {"pid": process.pid, "returncode": process.poll()}
                for name, process in controls.items()
            },
        }

    def current_status() -> dict | None:
        nonlocal coordinator_ready
        try:
            report = read_json(queue_status, max_bytes=MAX_QUEUE_DOCUMENT_BYTES)
            observed = report.get("observed_at_unix")
            if (
                report.get("queue_sha256") == queue_hash
                and type(observed) in (int, float)
                and math.isfinite(observed)
                and starts.get("coordinator", float("inf"))
                <= observed
                <= time.time() + 5
                and report.get("endpoint") == f"http://127.0.0.1:{port}"
            ):
                # Slow status publication still proves this instance started.
                # Only fresh reports may establish a verified terminal result.
                coordinator_ready = True
                if time.time() - observed <= 30:
                    return report
        except (OSError, ValueError, TypeError):
            pass
        return None

    def fleet_terminal_exit(code: int) -> bool:
        """A fresh, declared terminal reply is not a crashed control process."""
        if code not in {0, 1}:
            return False
        try:
            report = read_json(fleet_status, max_bytes=MAX_QUEUE_DOCUMENT_BYTES)
            observed = report.get("observed_at_unix")
            nodes = report.get("nodes", {})
            return (
                report.get("fleet_sha256") == content_hash(fleet_document)
                and type(observed) in (int, float)
                and math.isfinite(observed)
                and starts.get("fleet", float("inf")) <= observed <= time.time() + 5
                and report.get("batch", {}).get("terminal") is True
                and set(nodes) == {
                    node["plan"]["node_id"] for node in fleet_document["nodes"]
                }
                and all(
                    row.get("status") == "observed"
                    and row.get("batch", {}).get("terminal") is True
                    and row.get("batch", {}).get("controller_error") is False
                    for row in nodes.values()
                )
            )
        except (OSError, ValueError, KeyError, TypeError):
            return False

    _private(state, create=True)
    with _lock(state / "batch-service.lock"):
        log_root = state / "batch-service-logs"
        _private(log_root, create=True)
        if threading.current_thread() is threading.main_thread():
            for sig in (signal.SIGINT, signal.SIGTERM):
                old_handlers[sig] = signal.signal(sig, lambda *_: stop.set())
        try:
            while not stop.is_set():
                report = current_status()
                if (
                    report is not None
                    and report.get("batch", {}).get("terminal") is True
                    and report.get("lifecycle", {}).get("terminal_verified") is True
                ):
                    outcome = (
                        "accepted"
                        if report["batch"].get("successful") is True
                        else "blocked"
                    )
                    reason = "verified_queue_terminal"
                    break
                failure = False
                for name, process in tuple(controls.items()):
                    code = process.poll()
                    if code is None:
                        continue
                    logs.pop(name).close()
                    del controls[name]
                    if (
                        name == "fleet"
                        and fleet_terminal_exit(code)
                    ):
                        # A terminal fleet is not a crashed fleet, even when
                        # its coordinator report is missing or stale. Do not
                        # relaunch remote controllers just to recover evidence.
                        outcome = "blocked"
                        reason = (
                            "queue_terminal_lifecycle_unverified"
                            if report is not None
                            and report.get("batch", {}).get("terminal") is True
                            else "fleet_terminal_queue_unconfirmed"
                        )
                        failure = True
                        break
                    if code == 2 or counts[name] >= max_restarts:
                        outcome, reason = (
                            "failed",
                            f"{name}_exit_{code}: restart_budget_or_config_error",
                        )
                        failure = True
                        break
                    counts[name] += 1
                    next_start[name] = time.monotonic() + min(
                        30, base_delay_s * 2 ** min(counts[name] - 1, 10)
                    )
                if failure:
                    break
                if "coordinator" not in controls:
                    coordinator_ready = False
                    readiness = "starting"
                    coordinator_unready_since = None
                elif report is not None:
                    coordinator_ready = True
                    readiness = "ready"
                    coordinator_unready_since = None
                elif coordinator_ready:
                    readiness = "degraded"
                    coordinator_unready_since = None
                elif coordinator_unready_since is None:
                    coordinator_unready_since = time.time()
                if (coordinator_unready_since is not None
                        and time.time() - coordinator_unready_since > readiness_timeout_s):
                    outcome, reason = "failed", "coordinator_readiness_timeout"
                    break
                for name in commands:
                    if name in controls or time.monotonic() < next_start[name]:
                        continue
                    if name == "fleet" and (
                        not coordinator_ready or "coordinator" not in controls
                    ):
                        continue
                    if any(
                        content_hash(protected_document(Path(p))) != digest
                        for p, digest in pins.items()
                    ):
                        raise ValueError(
                            "batch service input changed; resume original immutable files"
                        )
                    log = (
                        log_root / f"{time.time_ns()}-{name}-{counts[name]}.log"
                    ).open("xb")
                    started_at = time.time()
                    try:
                        process = subprocess.Popen(
                            commands[name],
                            stdin=subprocess.DEVNULL,
                            stdout=log,
                            stderr=subprocess.STDOUT,
                            start_new_session=True,
                        )
                    except BaseException:
                        log.close()
                        raise
                    controls[name], logs[name] = process, log
                    starts[name] = started_at
                    if name == "coordinator":
                        coordinator_ready = False
                        readiness = "starting"
                        coordinator_unready_since = started_at
                outcome, reason = "running", "observing_original_controls"
                if readiness == "degraded":
                    reason = "coordinator_status_stale_or_unavailable"
                write_json(service_status, snapshot(), replace=True)
                stop.wait(poll_s)
            if stop.is_set():
                outcome, reason = "interrupted", "service_stop_requested"
        except BaseException as exc:
            outcome, reason = "failed", "service_exception"
            service_error = f"{type(exc).__name__}: {exc}"
            raise
        finally:
            if outcome == "running":
                outcome, reason = "failed", "service_exception"

            def record_cleanup_error(name: str, action: str, exc: Exception) -> None:
                process = controls.get(name)
                error = {
                    "control": name,
                    "pid": process.pid if process is not None else None,
                    "action": action,
                    "error": f"{type(exc).__name__}: {exc}",
                }
                cleanup_errors.append(error)
                print(f"batch-service {outcome}: {reason}; {error}", file=sys.stderr)

            def persist_terminal_status() -> dict:
                # Keep the initiating reason available even when storage fails.
                result = {"outcome": outcome, "reason": reason,
                          "service_error": service_error,
                          "cleanup_errors": list(cleanup_errors)}
                try:
                    result = snapshot()
                    write_json(service_status, result, replace=True)
                except Exception as exc:
                    record_cleanup_error("service", "write_terminal_status", exc)
                    result["cleanup_errors"] = list(cleanup_errors)
                return result

            print(f"batch-service {outcome}: {reason}; service_error={service_error}",
                  file=sys.stderr, flush=True)
            result = persist_terminal_status()
            # Only processes created by this invocation are signaled. The fleet
            # performs its existing tunnel cleanup; remote workers are not killed.
            for name, process in controls.items():
                try:
                    if process.poll() is None:
                        process.terminate()
                except Exception as exc:
                    record_cleanup_error(name, "terminate", exc)
            for name, process in controls.items():
                try:
                    process.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    try:
                        process.kill()
                        process.wait(timeout=5)
                    except Exception as exc:
                        record_cleanup_error(name, "kill_and_wait", exc)
                except Exception as exc:
                    record_cleanup_error(name, "wait", exc)
            for name, log in logs.items():
                try:
                    log.close()
                except Exception as exc:
                    record_cleanup_error(name, "close_log", exc)
            for sig, handler in old_handlers.items():
                try:
                    signal.signal(sig, handler)
                except Exception as exc:
                    record_cleanup_error("service", "restore_signal", exc)
            result = persist_terminal_status()
    return result
