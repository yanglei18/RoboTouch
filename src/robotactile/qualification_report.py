"""Offline Clean smoke evidence; never a launcher or a formal acceptance gate."""

from __future__ import annotations

from collections import Counter
from pathlib import Path

from robotactile.artifacts import read_json
from robotactile.evaluation import validate_episode_receipt
from robotactile.linux_executor import GPUState, Limits, UnitState
from robotactile.protocol import content_hash, require_sha256
from robotactile.results import ExecutionOwner

QUALIFICATION_ARTIFACTS = (
    "config.json",
    "request.json",
    "workspace/started.json",
    "workspace/progress.json",
    "workspace/worker.json",
    "workspace/episode.json",
)


def validate_episode(document: dict, request_sha256: str) -> dict:
    """Read the retired Clean receipt schema; timeout is never task success."""
    if (
        document.get("schema") != "robotactile.clean-qualification-episode.v1"
        or document.get("request_sha256") != request_sha256
        or document.get("condition") != "Clean"
    ):
        raise ValueError("qualification episode identity mismatch")
    return validate_episode_receipt(document, require_clean=True)


def _read_run(root: Path) -> dict:
    report = read_json(root / "report.json")
    if report.get("schema") != "robotactile.clean-qualification-report.v1":
        raise ValueError("not a Clean qualification report")
    evidence = report.get("evidence")
    if not isinstance(evidence, dict) or "config.json" not in evidence:
        raise ValueError("no artifact hashes; legacy report remains readable directly")
    if set(evidence) - set(QUALIFICATION_ARTIFACTS):
        raise ValueError("unknown qualification artifact")
    documents = {}
    for name in QUALIFICATION_ARTIFACTS:
        try:
            value = read_json(root / name, max_bytes=32 * 1024 * 1024)
        except FileNotFoundError:
            if name in evidence:
                raise ValueError(f"missing recorded artifact: {name}") from None
            continue
        if content_hash(value) != evidence.get(name):
            raise ValueError(f"artifact hash mismatch: {name}")
        documents[name] = value
    config = documents["config.json"]
    if content_hash(config) != report.get("config_sha256"):
        raise ValueError("config identity mismatch")
    require_sha256(config["factory_sha256"])
    checks = dict.fromkeys(
        (
            "factory_entry_source",
            "episode_spec",
            "clean_episode",
            "worker_exit",
            "process_cleanup",
            "gpu_idle_healthy_before",
            "gpu_idle_healthy_after",
        ),
        "not_checked",
    )
    result = {
        "run": str(root),
        "status": "failed",
        "config_sha256": content_hash(config),
        "factory": config["factory"],
        "factory_sha256": config["factory_sha256"],
        "worker_runtime": report.get("worker_runtime"),
        "execution_identity": report.get("execution_identity"),
        "checks": checks,
        "errors": [],
        "finished_at_unix": report.get("finished_at_unix"),
    }
    for field in ("error", "cleanup_error", "evidence_errors"):
        if report.get(field):
            result["errors"].append({field: report[field]})
    request = documents.get("request.json")
    if request is not None:
        owner = ExecutionOwner.from_dict(report["owner"])
        if (
            request.get("config") != config
            or request.get("owner_sha256") != owner.sha256
            or owner.binding_sha256 != content_hash(config)
            or owner.gpu_uuid != config["gpu_uuid"]
            or owner.policy_sha256 != Limits(**config["limits"]).sha256
        ):
            raise ValueError("request/owner/config binding mismatch")
        result["owner_sha256"] = owner.sha256
        result["request_sha256"] = content_hash(request)
        result["gpu_uuid"] = owner.gpu_uuid
        for name, document in documents.items():
            if name.startswith("workspace/") and document.get(
                "request_sha256"
            ) != content_hash(request):
                raise ValueError(f"request identity mismatch: {name}")
    elif any(name.startswith("workspace/") for name in documents):
        raise ValueError("worker artifacts without a recorded request")

    progress = documents.get("workspace/progress.json")
    if progress is not None:
        result["last_stage"] = progress.get("stage")
        result["last_progress_at_unix"] = progress.get("observed_at_unix")
    worker = documents.get("workspace/worker.json")
    if worker is not None:
        if (
            worker.get("schema") != "robotactile.clean-qualification-worker.v1"
            or any(
                type(worker.get(field)) is not bool
                for field in ("factory_loaded", "factory_ready")
            )
            or worker.get("status") not in ("passed", "failed")
        ):
            raise ValueError("invalid worker report")
        checks["factory_entry_source"] = (
            "passed" if worker["factory_loaded"] else "failed"
        )
        # This precedes backend/policy constructors inside the episode engine.
        checks["episode_spec"] = "passed" if worker["factory_ready"] else "failed"
        result["last_stage"] = worker.get("last_stage")
        if worker.get("error"):
            result["errors"].append({"worker_error": worker["error"]})

    episode = documents.get("workspace/episode.json")
    if episode is not None:
        try:
            result["episode"] = validate_episode(episode, content_hash(request))
            checks["clean_episode"] = "passed"
        except (ValueError, KeyError, TypeError) as exc:
            checks["clean_episode"] = "failed"
            result["errors"].append({"episode_error": str(exc)})
            details = episode.get("episode")
            if isinstance(details, dict):
                for field in ("failure", "cleanup_errors"):
                    if details.get(field):
                        result["errors"].append({f"episode_{field}": details[field]})
    if "terminal" in report:
        terminal = UnitState(**report["terminal"])
        checks["worker_exit"] = "passed" if terminal.exit_code == 0 else "failed"
        checks["process_cleanup"] = (
            "passed"
            if terminal.stopped
            and terminal.descendants_empty
            and not terminal.active
            and not terminal.pending
            else "failed"
        )
    for phase in ("pre", "post"):
        if f"{phase}_probe" in report:
            probe = GPUState(**report[f"{phase}_probe"])
            checks[f"gpu_idle_healthy_{'before' if phase == 'pre' else 'after'}"] = (
                "passed"
                if probe.clients_absent is True
                and probe.healthy is True
                and not probe.error
                else "failed"
            )
    if (
        report.get("status") == "passed"
        and worker is not None
        and worker["status"] == "passed"
        and "workspace/started.json" in documents
        and all(value == "passed" for value in checks.values())
        and not result["errors"]
    ):
        result["status"] = "passed"
    return result


def read_qualifications(runs: list[Path]) -> dict:
    """Read each invocation once; copied directories cannot inflate the summary.

    Hashes protect against accidental mixing, not malicious same-UID changes.
    Reports are historical snapshots, not live GPU telemetry. Reading never loads
    factories, launches workers, contacts hosts, or updates the campaign ledger.
    """
    if not runs:
        raise ValueError("at least one qualification run is required")
    rows = []
    seen_paths: set[Path] = set()
    seen_owners: set[str] = set()
    for run in runs:
        root = run.absolute()
        if root in seen_paths:
            raise ValueError(f"duplicate qualification directory: {root}")
        seen_paths.add(root)
        try:
            row = _read_run(root)
        except FileNotFoundError:
            row = {
                "run": str(root),
                "status": "incomplete",
                "errors": ["no final report"],
            }
        except (
            OSError,
            ValueError,
            KeyError,
            TypeError,
            AttributeError,
            IndexError,
        ) as exc:
            row = {"run": str(root), "status": "unverifiable", "errors": [str(exc)]}
        owner = row.get("owner_sha256")
        if owner is not None:
            if owner in seen_owners:
                raise ValueError(
                    "duplicate execution owner; copied runs are not new evidence"
                )
            seen_owners.add(owner)
        rows.append(row)
    return {
        "schema": "robotactile.clean-qualification-summary.v1",
        "evidence_tier": "non-formal Clean execution integrity; trusted controller observations",
        "formal_results_added": 0,
        "independent_scientific_scoring": False,
        "server_tensor_proof": False,
        "full_formal_semantics_qualified": False,
        "native_batch_qualified": False,
        "unverified_layers": [
            "assets",
            "dependency_closure",
            "renderer",
            "native_model",
            "server_tensor",
        ],
        "counts": dict(Counter(row["status"] for row in rows)),
        "runs": rows,
    }
