"""Read-only recorded ledger facts; no payload revalidation or scientific scoring."""

from __future__ import annotations

import json
import math
import time
from collections import Counter
from collections.abc import Iterable
from copy import deepcopy
from pathlib import Path

from robotactile.continuation import AcceptedIndex
from robotactile.ledger import Ledger
from robotactile.protocol import (
    FrozenProtocol,
    canonical_json,
    content_hash,
    require_sha256,
)
from robotactile.results import (
    CleanupReceipt,
    ConditionResult,
    ExecutionBinding,
    ExecutionOwner,
    Failure,
    FailureKind,
    validate_group,
)
from robotactile.scoring import _rates


def source_freshness(snapshot: dict | None, *, now=None, stale_after_s=30) -> dict:
    """Keep last known facts; unavailable/stale is never invented zero progress."""
    now = time.time() if now is None else now
    if snapshot is None:
        return {
            "availability": "unavailable",
            "source_timestamp": None,
            "age_s": None,
            "snapshot": None,
        }
    timestamp = snapshot.get("observed_at_unix")
    if type(timestamp) not in (int, float) or not math.isfinite(timestamp):
        raise ValueError("source timestamp must be finite")
    age = max(0, now - timestamp)
    return {
        "availability": "stale" if age > stale_after_s else "current",
        "source_timestamp": timestamp,
        "age_s": age,
        "snapshot": snapshot,
    }


def _jobs(plan: dict, protocol: FrozenProtocol) -> dict[str, dict]:
    if plan.get("schema") != "robotactile.supervised-plan.v1":
        raise ValueError("explicit supervised-plan required")
    if FrozenProtocol.from_dict(plan["protocol"]).sha256 != protocol.sha256:
        raise ValueError("foreign plan protocol")
    jobs = {}
    for job in plan["jobs"]:
        binding = ExecutionBinding.from_dict(job["binding"])
        if binding.key not in protocol.group_keys():
            raise ValueError("foreign plan binding")
        if binding.attempt_id in jobs:
            raise ValueError("duplicate plan attempt")
        jobs[binding.attempt_id] = job
    return jobs


def _check_attempt(
    protocol: FrozenProtocol, attempt: dict, jobs: dict[str, dict]
) -> ExecutionBinding:
    binding = ExecutionBinding.from_dict(attempt["binding"])
    job = jobs.get(attempt["id"])
    if (
        job is None
        or binding.attempt_id != attempt["id"]
        or canonical_json(job["binding"]) != canonical_json(attempt["binding"])
    ):
        raise ValueError("attempt binding is absent from source plan")
    if type(attempt["accepted"]) is not bool:
        raise ValueError("accepted flag must be boolean")
    if type(attempt["updated"]) not in (int, float) or not math.isfinite(
        attempt["updated"]
    ):
        raise ValueError("attempt timestamp must be finite")
    if attempt["failure"] is not None:
        Failure.from_dict(attempt["failure"])
    if attempt["accepted"]:
        if attempt["state"] != "accepted" or not attempt["package_sha256"]:
            raise ValueError("accepted requires a published package")
        require_sha256(attempt["package_sha256"])
        if attempt["receipt"] is None:
            raise ValueError("accepted requires cleanup receipt")
        receipt = CleanupReceipt.from_dict(attempt["receipt"])
        if not receipt.verified or receipt.owner.binding_sha256 != binding.sha256:
            raise ValueError("accepted requires verified cleanup for the same binding")
        errors = validate_group(
            protocol, binding, tuple(ConditionResult(**r) for r in attempt["results"])
        )
        failure = Failure.from_dict(attempt["failure"]) if attempt["failure"] else None
        if errors or (failure is not None and failure.kind is not FailureKind.CLEANUP):
            raise ValueError("invalid recorded accepted group: " + ",".join(errors))
    elif attempt["state"] == "accepted":
        raise ValueError("accepted state lacks unique accepted registration")
    return binding


def read_batch_source(plan_path: Path, ledger_path: Path) -> dict:
    """Snapshot an existing matching DB in mode=ro; never create or scan artifacts."""
    plan_path, ledger_path = plan_path.resolve(), ledger_path.resolve()
    plan = json.loads(plan_path.read_text())
    protocol = FrozenProtocol.from_dict(plan["protocol"])
    jobs = _jobs(plan, protocol)
    attempts = []
    with Ledger(ledger_path, protocol, readonly=True) as ledger:
        ledger.db.execute("BEGIN")
        registered = {
            row["attempt_id"]: row["group_key"]
            for row in ledger.db.execute(
                "SELECT * FROM accepted WHERE protocol=?", (protocol.sha256,)
            )
        }
        rows = ledger.db.execute(
            "SELECT a.*,p.results AS publication_results,p.failure AS publication_failure,"
            "p.package_sha256,p.receipt AS publication_receipt,s.receipt,s.owner "
            "FROM attempts a LEFT JOIN publications p ON p.attempt_id=a.id "
            "LEFT JOIN supervised_executions s ON s.attempt_id=a.id "
            "WHERE a.protocol=? ORDER BY a.updated,a.id",
            (protocol.sha256,),
        ).fetchall()
        for row in rows:
            binding_raw = json.loads(row["binding"])
            binding = ExecutionBinding.from_dict(binding_raw)
            if (
                row["binding_hash"] != binding.sha256
                or row["group_key"] != binding.key.token
            ):
                raise ValueError("ledger binding identity mismatch")
            published = row["publication_results"] is not None
            receipt_raw = row["receipt"] or row["publication_receipt"]
            attempt = {
                "id": row["id"],
                "binding": binding_raw,
                "state": row["state"],
                "failure": json.loads(row["publication_failure"] or "null")
                if published
                else json.loads(row["failure"] or "null"),
                "results": json.loads(
                    (row["publication_results"] if published else row["results"])
                    or "[]"
                ),
                "receipt": json.loads(receipt_raw) if receipt_raw else None,
                "package_sha256": row["package_sha256"],
                "accepted": row["id"] in registered,
                "updated": float(row["updated"]),
            }
            _check_attempt(protocol, attempt, jobs)
            if attempt["accepted"]:
                if not published or registered[row["id"]] != binding.key.token:
                    raise ValueError(
                        "accepted requires unique published group registration"
                    )
                receipt = CleanupReceipt.from_dict(attempt["receipt"])
                if (
                    row["owner"] is None
                    or ExecutionOwner.from_dict(json.loads(row["owner"]))
                    != receipt.owner
                ):
                    raise ValueError("cleanup owner differs from supervised execution")
                if (
                    row["publication_receipt"]
                    and json.loads(row["publication_receipt"]) != attempt["receipt"]
                ):
                    raise ValueError("publication and cleanup receipts differ")
            attempt.update(
                job=deepcopy(jobs[row["id"]]),
                source_node_id=plan["node_id"],
                artifact_uri=str(Path(plan["artifact_store"]) / binding.sha256),
            )
            attempts.append(attempt)
        if set(registered) - {a["id"] for a in attempts}:
            raise ValueError("accepted registration has no matching attempt")
    return {
        "schema": "robotactile.batch-source.v1",
        "protocol": protocol.document,
        "source": {
            "plan": str(plan_path),
            "ledger": str(ledger_path),
            "plan_sha256": content_hash(plan),
            "captured_at_unix": time.time(),
        },
        "plan": plan,
        "attempts": attempts,
    }


def merge_batch_sources(sources: Iterable[dict]) -> dict:
    """Merge exact recorded attempts, rejecting conflicting snapshots and groups."""
    protocol = None
    provenance: dict[str, dict] = {}
    attempts: dict[str, dict] = {}
    accepted: dict[str, dict] = {}
    planned: set[str] = set()
    for source in sources:
        if source.get("schema") != "robotactile.batch-source.v1":
            raise ValueError("batch-source schema required")
        current = FrozenProtocol.from_dict(source["protocol"])
        if protocol is None:
            protocol = current
        elif protocol.canonical != current.canonical:
            raise ValueError("cannot merge foreign protocols")
        plan = source["plan"]
        jobs = _jobs(plan, current)
        meta = source["source"]
        if content_hash(plan) != meta["plan_sha256"]:
            raise ValueError("source plan hash mismatch")
        identity = canonical_json(
            {k: v for k, v in meta.items() if k != "captured_at_unix"}
        )
        provenance.setdefault(identity, deepcopy(meta))
        planned.update(
            ExecutionBinding.from_dict(j["binding"]).key.token for j in jobs.values()
        )
        for raw in source["attempts"]:
            binding = _check_attempt(current, raw, jobs)
            attempt = deepcopy(raw)
            attempt.update(
                job=deepcopy(jobs[binding.attempt_id]),
                source_node_id=plan["node_id"],
                artifact_uri=str(Path(plan["artifact_store"]) / binding.sha256),
            )
            old = attempts.get(binding.attempt_id)
            if old is not None:
                if old != attempt:
                    raise ValueError("conflicting attempt snapshots or bindings")
                continue
            attempts[binding.attempt_id] = attempt
            if attempt["accepted"]:
                if binding.key.token in accepted:
                    raise ValueError(
                        "duplicate accepted group across attempts or nodes"
                    )
                accepted[binding.key.token] = attempt
    if protocol is None:
        raise ValueError("at least one batch source required")
    rows = []
    for token in sorted(accepted):
        attempt = accepted[token]
        key = attempt["binding"]["key"]
        rows.append(
            {
                "model": key["model"],
                "task": key["task"],
                "seed": key["seed"],
                "artifact_sha256": attempt["package_sha256"],
                "artifact_uri": attempt["artifact_uri"],
            }
        )
    index_doc = {
        "schema": "robotactile.accepted-index.v1",
        "protocol_sha256": protocol.sha256,
        "source": {
            "kind": "trusted-ledger-metadata",
            "sources": list(provenance.values()),
            "scope": "recorded facts; not independent scientific revalidation",
        },
        "groups": rows,
    }
    index = AcceptedIndex.from_dict(index_doc, expected_sha256=content_hash(index_doc))
    return {
        "schema": "robotactile.batch-records.v1",
        "protocol": protocol.document,
        "sources": list(provenance.values()),
        "attempts": sorted(attempts.values(), key=lambda a: (a["updated"], a["id"])),
        "planned_group_tokens": sorted(planned),
        "accepted_index": index.descriptor,
    }


def batch_metrics(records: dict) -> dict:
    """Accepted-only paired facts; partial attempts and task failure never retry."""
    if records.get("schema") != "robotactile.batch-records.v1":
        raise ValueError("batch-records schema required")
    protocol = FrozenProtocol.from_dict(records["protocol"])
    doc = protocol.document
    attempts = records["attempts"]
    qualified = {}
    latest = {}
    for attempt in attempts:
        binding = ExecutionBinding.from_dict(attempt["binding"])
        _check_attempt(protocol, attempt, {attempt["id"]: attempt["job"]})
        previous = latest.get(binding.key.token)
        if previous is None or (attempt["updated"], attempt["id"]) > (
            previous["updated"],
            previous["id"],
        ):
            latest[binding.key.token] = attempt
        if attempt["accepted"]:
            if binding.key in qualified:
                raise ValueError("duplicate accepted group")
            qualified[binding.key] = {r["condition"]: r for r in attempt["results"]}
    cells = []
    model_conditions = []
    for model in doc["models"]:
        for condition, rule in doc["conditions"].items():
            unsupported = model in rule["unsupported_models"]
            all_pairs = []
            all_outcomes: Counter[str] = Counter()
            for task in doc["tasks"]:
                groups = [
                    v
                    for k, v in qualified.items()
                    if k.model == model and k.task == task
                ]
                pairs = (
                    []
                    if unsupported
                    else [
                        (
                            v["Clean"]["outcome"] == "success",
                            v[condition]["outcome"] == "success",
                        )
                        for v in groups
                        if "Clean" in v
                        and v["Clean"]["score_eligible"]
                        and v[condition]["score_eligible"]
                    ]
                )
                outcomes = Counter(v[condition]["outcome"] for v in groups)
                row = {
                    "model": model,
                    "task": task,
                    "condition": condition,
                    "outcomes": dict(outcomes),
                    "declared_unsupported_trials": len(doc["seeds"])
                    if unsupported
                    else 0,
                    "verified_unsupported_trials": len(groups) if unsupported else 0,
                }
                if unsupported:
                    row.update(
                        status="unsupported",
                        expected_trials=0,
                        numerator=0,
                        denominator=0,
                        success_rate=None,
                        paired_count=0,
                        clean_minus_condition=None,
                        paired_outcomes={},
                    )
                else:
                    row.update(
                        _rates(len(doc["seeds"]), pairs, clean=condition == "Clean")
                    )
                cells.append(row)
                all_pairs.extend(pairs)
                all_outcomes.update(outcomes)
            overall = {
                "model": model,
                "condition": condition,
                "outcomes": dict(all_outcomes),
                "verified_unsupported_trials": sum(all_outcomes.values())
                if unsupported
                else 0,
            }
            if unsupported:
                overall.update(
                    status="unsupported",
                    numerator=0,
                    denominator=0,
                    success_rate=None,
                    paired_count=0,
                    clean_minus_condition=None,
                    paired_outcomes={},
                )
            else:
                overall.update(
                    _rates(
                        len(doc["tasks"]) * len(doc["seeds"]),
                        all_pairs,
                        clean=condition == "Clean",
                    )
                )
            model_conditions.append(overall)
    return {
        "schema": "robotactile.batch-metrics.v1",
        "protocol_sha256": protocol.sha256,
        "evidence_tier": doc["evidence_tier"],
        "sources": deepcopy(records["sources"]),
        "expected_groups": len(protocol.group_keys()),
        "planned_cohort_groups": len(records["planned_group_tokens"]),
        "accepted_unique_groups": len(qualified),
        "condition_artifacts": sum(len(v) for v in qualified.values()),
        "accepted_cleanup_verified": len(qualified),
        "attempt_cleanup_verified": sum(
            bool(a["receipt"] and CleanupReceipt.from_dict(a["receipt"]).verified)
            for a in attempts
        ),
        "latest_group_states": dict(Counter(a["state"] for a in latest.values())),
        "latest_groups": [
            {"key": a["binding"]["key"], "attempt_id": a["id"], "state": a["state"]}
            for a in latest.values()
        ],
        "failed_attempts": [
            a
            for a in attempts
            if not a["accepted"]
            and (
                a["failure"] is not None
                or a["state"] in {"blocked", "retryable", "fenced"}
            )
        ],
        "partial_attempts": [
            a["id"] for a in attempts if not a["accepted"] and a["results"]
        ],
        "cells": cells,
        "model_conditions": model_conditions,
        "formal_results_added": 0,
        "scope": {
            "outcome_source": "trusted recorded ledger publication facts",
            "independent_scientific_revalidation": False,
            "payloads_revalidated": False,
            "cross_attempt_condition_merging": False,
            "task_failure_is_retry_trigger": False,
        },
    }
