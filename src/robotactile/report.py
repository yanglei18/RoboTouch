"""Offline integrity report for synthetic execution receipts, without a ledger.

Checksums detect incomplete/changed artifacts, not malicious replacement of both
data and index. This does not revalidate raw noise tensors or score real models.
"""

from __future__ import annotations

import hashlib
import json
from collections import Counter
from pathlib import Path

from robotactile.evaluation import validate_condition_receipt, validate_episode_receipt
from robotactile.kernel.contracts import canonical_hash
from robotactile.kernel.manifests import FaultManifest
from robotactile.protocol import FrozenProtocol, GroupKey
from robotactile.results import ConditionResult, ExecutionBinding, validate_group
from robotactile.session import InputReceipt


def _read_checked(root: Path, relative: str, digest: str) -> dict:
    path = (root / relative).resolve()
    if Path(relative).is_absolute() or not path.is_relative_to(root.resolve()):
        raise ValueError("artifact path must remain inside the run directory")
    payload = path.read_bytes()
    if hashlib.sha256(payload).hexdigest() != digest:
        raise ValueError(f"artifact checksum mismatch: {relative}")
    return json.loads(payload)


def _check_receipt(result: ConditionResult, episode: dict) -> None:
    if episode["schema"] != "robotactile.episode.v1":
        raise ValueError("unknown episode receipt schema")
    if episode["execution_contract"] != "one-observation-per-action-v1":
        raise ValueError("unsupported execution contract")
    if (result.outcome, result.observation_count, result.delivery_valid) != (
        episode["outcome"],
        episode["observation_count"],
        episode["delivery_valid"],
    ):
        raise ValueError("condition and episode receipt disagree")
    inputs = tuple(
        InputReceipt(
            row["observation_index"],
            row["clean_observation_sha256"],
            row["delivered_observation_sha256"],
        )
        for row in episode["inputs"]
    )
    if (
        canonical_hash(inputs) != result.input_receipt_sha256
        or canonical_hash(inputs) != episode["input_receipt_sha256"]
    ):
        raise ValueError("policy input receipt hash mismatch")
    if len(inputs) != episode["query_count"]:
        raise ValueError("policy query count mismatch")
    if result.score_eligible:
        commits = episode["commits"]
        observations = [i for c in commits for i in c["observation_indices"]]
        action_count = sum(len(c["executed_actions"]) for c in commits)
        native = episode["native_step_ids"]
        if (
            not episode["cleanup_confirmed"]
            or episode["cleanup_errors"]
            or episode["failure"] is not None
        ):
            raise ValueError("eligible result has a failure or unconfirmed cleanup")
        if action_count != episode["action_count"] or observations != list(
            range(1, result.observation_count)
        ):
            raise ValueError("incomplete action/observation receipt")
        if (
            len(observations) != action_count
            or len(native) != action_count
            or any(b <= a for a, b in zip(native, native[1:], strict=False))
        ):
            raise ValueError("invalid action cadence or native step receipt")
        if len(commits) != len(inputs):
            raise ValueError("missing policy commit")


def read_report(run: Path) -> dict[str, object]:
    """Read explicit artifacts only; never trust summary.json or a live database."""
    index = json.loads((run / "artifacts.json").read_text(encoding="utf-8"))
    if index["schema"] != "robotactile.synthetic-artifacts.v1":
        raise ValueError("report currently supports synthetic receipts only")
    protocol = FrozenProtocol.from_dict(
        _read_checked(run, "protocol.json", index["protocol_file_sha256"])
    )
    if (
        protocol.sha256 != index["protocol_sha256"]
        or protocol.document["evidence_tier"] != "synthetic"
    ):
        raise ValueError("wrong protocol identity or evidence tier")
    expected = set(protocol.group_keys())
    seen: set[GroupKey] = set()
    paths: set[str] = set()
    groups = []
    for entry in index["groups"]:
        binding_doc = dict(entry["binding"])
        binding_doc["key"] = GroupKey(**binding_doc["key"])
        binding = ExecutionBinding(**binding_doc)
        if binding.key not in expected or binding.key in seen:
            raise ValueError("foreign or duplicate group")
        seen.add(binding.key)
        results = []
        details = []
        for condition, artifact in entry["artifacts"].items():
            if artifact["path"] in paths:
                raise ValueError("duplicate artifact path")
            paths.add(artifact["path"])
            document = _read_checked(run, artifact["path"], artifact["sha256"])
            episode = document.get("episode", {})
            if document.get("schema") == "robotactile.condition.v1":
                result = validate_condition_receipt(
                    protocol, binding, condition, document
                )
                if result.score_eligible:
                    # Unlike the supervised publication path, this standalone
                    # report has no external cleanup receipt to complete recovery.
                    validate_episode_receipt(
                        document, require_clean=condition == "Clean"
                    )
            else:
                # Read-only compatibility for existing alpha result packages.
                if (
                    document["schema"] != "robotactile.synthetic-condition.v1"
                    or document["evidence_tier"] != "synthetic"
                ):
                    raise ValueError("unknown condition schema or evidence tier")
                result = ConditionResult(**document["result"])
                if (
                    result.condition != condition
                    or result.binding_sha256 != binding.sha256
                ):
                    raise ValueError("foreign condition or execution binding")
                _check_receipt(result, episode)
                manifest_doc = protocol.document["semantics"]["manifests"][condition]
                manifest_sha = (
                    FaultManifest.from_dict(manifest_doc).sha256
                    if manifest_doc
                    else None
                )
                if result.score_eligible and episode["manifest_sha256"] != manifest_sha:
                    raise ValueError(
                        "episode fault manifest does not match frozen protocol"
                    )
            results.append(result)
            details.append(
                {
                    "condition": condition,
                    "outcome": result.outcome,
                    "delivery_valid": result.delivery_valid,
                    "observations": result.observation_count,
                    "queries": episode.get("query_count", 0),
                    "actions": episode.get("action_count", 0),
                    "query_observation_indices": [
                        i["observation_index"] for i in episode.get("inputs", [])
                    ],
                    "cleanup_confirmed": episode.get("cleanup_confirmed"),
                }
            )
        errors = validate_group(protocol, binding, tuple(results))
        groups.append(
            {
                "model": binding.key.model,
                "task": binding.key.task,
                "seed": binding.key.seed,
                "receipt_checks_passed": not errors,
                "conditions_present": len(results),
                "outcomes": dict(Counter(r.outcome for r in results)),
                "acceptance_errors": errors,
                "conditions": details,
            }
        )
    return {
        "evidence_tier": "synthetic",
        "verification_scope": "artifact_and_execution_receipt_integrity",
        "protocol_sha256": protocol.sha256,
        "expected_groups": len(expected),
        "missing_groups": len(expected - seen),
        "receipt_valid_groups": sum(g["receipt_checks_passed"] for g in groups),
        "groups": groups,
        "warning": "No real-model score or raw-tensor revalidation; timeout is not task success.",
    }


def validate_synthetic_attempt(protocol, binding, payload):
    """Controller-side receipt validator for synthetic workers, NOT real scoring.

    Reconstruct eligibility from episode evidence rather than trusting candidate
    flags. Real-model protocols require a different, independently qualified
    scientific validator; this function refuses them.
    """
    from robotactile.artifacts import Validation, read_json
    from robotactile.demo import demo_protocol
    from robotactile.results import Failure, FailureKind

    if protocol.document["evidence_tier"] != "synthetic" or protocol.sha256 not in {
        demo_protocol(profile).sha256 for profile in ("step", "chunk", "both")
    }:
        raise ValueError("validator supports only the exact synthetic demo protocol")
    try:
        candidate = read_json(payload / "candidate.json")
    except FileNotFoundError:
        return Validation(
            (),
            Failure(
                "worker_lost", FailureKind.TRANSIENT, "worker candidate never persisted"
            ),
        )
    if (
        candidate.get("schema") != "robotactile.worker-candidate.v1"
        or candidate.get("binding_sha256") != binding.sha256
        or candidate.get("protocol_sha256") != protocol.sha256
    ):
        raise ValueError("foreign worker candidate")
    failure = (
        Failure.from_dict(candidate["failure"]) if candidate.get("failure") else None
    )
    if candidate.get("phase") not in (
        "constructing",
        "condition_terminal",
        "conditions_finished",
        "closed",
    ):
        raise ValueError("unknown worker candidate phase")
    records = []
    for condition in protocol.document["conditions"]:
        path = payload / "output" / f"{condition}.json"
        if not path.exists():
            failure = failure or Failure(
                "condition_artifact_missing", FailureKind.PROTOCOL
            )
            continue
        document = read_json(path)
        episode = document["episode"]
        if document.get("schema") == "robotactile.condition.v1":
            result = validate_condition_receipt(protocol, binding, condition, document)
            valid = result.score_eligible
        else:
            # Historical schema is accepted only by this synthetic validator.
            if (
                document.get("schema") != "robotactile.synthetic-condition.v1"
                or document.get("evidence_tier") != "synthetic"
            ):
                raise ValueError("unknown condition artifact")
            claims = ConditionResult(**document["result"])
            if claims.binding_sha256 != binding.sha256 or claims.condition != condition:
                raise ValueError("foreign condition artifact")
            episode = document["episode"]
            valid = (
                episode["delivery_valid"] is True
                and episode["cleanup_confirmed"] is True
                and episode["failure"] is None
                and not episode["cleanup_errors"]
            )
            result = ConditionResult(
                binding.sha256,
                condition,
                "crashed" if episode["outcome"] == "crash" else "completed",
                episode["outcome"],
                episode["observation_count"],
                True,
                episode["delivery_valid"],
                valid,
                episode["input_receipt_sha256"],
                "not_required",
            )
            _check_receipt(result, episode)
            manifest = protocol.document["semantics"]["manifests"][condition]
            expected_hash = (
                FaultManifest.from_dict(manifest).sha256 if manifest else None
            )
            if episode["manifest_sha256"] != expected_hash:
                raise ValueError("fault manifest changed")
        if valid and (
            result.outcome != "timeout"
            or episode["action_count"] != protocol.document["semantics"]["max_actions"]
        ):
            raise ValueError(
                "synthetic terminal does not match its fixed execution limit"
            )
        records.append(result)
    # Fully persisted terminal facts can survive a kill during final close even
    # when the worker never advanced its candidate phase. Resource release is
    # still a separate mandatory supervisor/ledger gate.
    if failure is None and validate_group(protocol, binding, tuple(records)):
        failure = Failure("worker_incomplete", FailureKind.DETERMINISTIC)
    return Validation(tuple(records), failure)
