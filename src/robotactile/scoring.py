"""Offline paired outcome statistics, independent of workers and ledgers.

Publication validators establish evidence eligibility. This module computes the
declared aggregate from those outcomes; it does not rejudge physical task success
or certify neural tensor consumption. Engineering smoke packages are not scores.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable, Iterable
from dataclasses import asdict
from pathlib import Path

from robotactile.artifacts import (
    PublishedAttempt,
    Validation,
    read_json,
    read_publication,
)
from robotactile.protocol import FrozenProtocol, GroupKey
from robotactile.results import ExecutionBinding, FailureKind, validate_group


def _rates(expected: int, pairs: list[tuple[bool, bool]], *, clean: bool) -> dict:
    """Known outcomes plus sharp missing-data bounds, not confidence intervals."""
    n = len(pairs)
    successes = sum(fault for _, fault in pairs)
    clean_successes = sum(clean for clean, _ in pairs)
    difference = clean_successes - successes
    missing = expected - n
    return {
        "status": "complete" if n == expected else "partial",
        "expected_trials": expected,
        "numerator": successes,
        "denominator": n,
        "unobserved_or_ineligible": missing,
        "success_rate": successes / n if n else None,
        "paired_clean_successes": clean_successes,
        "paired_count": n,
        "clean_minus_condition": difference / n if n else None,
        "paired_outcomes": {
            label: sum((clean, fault) == values for clean, fault in pairs)
            for label, values in (
                ("both_success", (True, True)),
                ("clean_only", (True, False)),
                ("condition_only", (False, True)),
                ("neither_success", (False, False)),
            )
        },
        "cohort_success_rate_bounds": [
            successes / expected,
            (successes + missing) / expected,
        ],
        "cohort_paired_drop_bounds": [0.0, 0.0]
        if clean
        else [(difference - missing) / expected, (difference + missing) / expected],
    }


def _check_protocol(protocol: FrozenProtocol) -> None:
    doc = protocol.document
    if doc["evidence_tier"] == "engineering":
        raise ValueError(
            "engineering smoke publications are not scientific score inputs"
        )
    if (
        "Clean" not in doc["conditions"]
        or doc["conditions"]["Clean"]["unsupported_models"]
    ):
        raise ValueError("paired scoring requires supported Clean for every model")


def score_publications(
    protocol: FrozenProtocol,
    publications: Iterable[tuple[ExecutionBinding, PublishedAttempt]],
) -> dict:
    """Score explicitly selected, already independently read/validated packages.

    One complete attempt per group; never merge conditions or choose the best
    attempt. Failed/unqualified groups remain visible and make coverage partial.
    Use read_scores for disk input so payloads and validator results are rechecked.
    """
    _check_protocol(protocol)
    doc = protocol.document
    expected = set(protocol.group_keys())
    selected: set[GroupKey] = set()
    qualified: dict[GroupKey, dict[str, str]] = {}
    rejected = []
    packages = []
    for binding, publication in publications:
        if binding.key not in expected or publication.binding_sha256 != binding.sha256:
            raise ValueError("foreign protocol or publication binding")
        if binding.key in selected:
            raise ValueError("duplicate group or multiple attempts; select exactly one")
        if publication.evidence_tier != doc["evidence_tier"]:
            raise ValueError("publication evidence tier differs from the protocol")
        selected.add(binding.key)
        errors = list(validate_group(protocol, binding, publication.results))
        # Same rule as Ledger.reconcile: independently verified external cleanup
        # may recover a complete attempt despite failed cooperative close.
        if (
            publication.failure is not None
            and publication.failure.kind is not FailureKind.CLEANUP
        ):
            errors.append("publication_failure:" + publication.failure.code)
        identity = {
            "model": binding.key.model,
            "task": binding.key.task,
            "seed": binding.key.seed,
            "attempt_id": binding.attempt_id,
            "binding_sha256": binding.sha256,
            "package_sha256": publication.package_sha256,
            "failure": asdict(publication.failure) if publication.failure else None,
        }
        packages.append(identity)
        if errors:
            rejected.append({**identity, "errors": errors})
        else:
            qualified[binding.key] = {
                result.condition: result.outcome for result in publication.results
            }

    cells = []
    model_conditions = []
    for model in doc["models"]:
        for condition, rule in doc["conditions"].items():
            total_pairs = []
            task_rates = []
            task_drops = []
            unsupported = model in rule["unsupported_models"]
            for task in doc["tasks"]:
                outcomes = [
                    value
                    for key, value in qualified.items()
                    if key.model == model and key.task == task
                ]
                pairs = (
                    []
                    if unsupported
                    else [
                        (row["Clean"] == "success", row[condition] == "success")
                        for row in outcomes
                    ]
                )
                row = {
                    "model": model,
                    "task": task,
                    "condition": condition,
                    "outcomes": dict(Counter(value[condition] for value in outcomes)),
                    "declared_unsupported_trials": len(doc["seeds"])
                    if unsupported
                    else 0,
                    "verified_unsupported_trials": len(outcomes) if unsupported else 0,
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
                    )
                else:
                    row.update(
                        _rates(len(doc["seeds"]), pairs, clean=condition == "Clean")
                    )
                cells.append(row)
                total_pairs.extend(pairs)
                task_rates.append(row["success_rate"])
                task_drops.append(row["clean_minus_condition"])
            overall = {"model": model, "condition": condition}
            if unsupported:
                overall.update(
                    status="unsupported",
                    expected_trials=0,
                    numerator=0,
                    denominator=0,
                    success_rate=None,
                    paired_count=0,
                    clean_minus_condition=None,
                )
            else:
                overall.update(
                    _rates(
                        len(doc["tasks"]) * len(doc["seeds"]),
                        total_pairs,
                        clean=condition == "Clean",
                    )
                )
            overall["equal_task_macro_success_rate"] = (
                sum(task_rates) / len(task_rates)
                if all(v is not None for v in task_rates)
                else None
            )
            overall["equal_task_macro_paired_drop"] = (
                sum(task_drops) / len(task_drops)
                if all(v is not None for v in task_drops)
                else None
            )
            model_conditions.append(overall)
    return {
        "schema": "robotactile.paired-outcome-score.v1",
        "metric_contract": "complete-attempt-paired-success-v1",
        "evidence_tier": doc["evidence_tier"],
        "protocol_sha256": protocol.sha256,
        "status": "complete" if len(qualified) == len(expected) else "partial",
        "expected_groups": len(expected),
        "selected_groups": len(selected),
        "qualified_groups": len(qualified),
        "missing_groups": [
            vars(key) for key in protocol.group_keys() if key not in selected
        ],
        "ineligible_groups": rejected,
        "packages": packages,
        "cells": cells,
        "model_conditions": model_conditions,
        "scope": {
            "clean_success_filter": False,
            "eligibility": "complete-attempt-under-frozen-protocol",
            "outcome_source": "independently-validated-publication-records",
            "task_success_rejudged_from_world_state": False,
            "raw_noise_or_tensor_verification_added_by_scorer": False,
            "sampling_uncertainty": "not_estimated",
            "coverage_bounds": "worst-best-case-missing-groups-not-confidence-intervals",
            "formal_results_added": 0,
        },
    }


def read_scores(
    protocol: FrozenProtocol,
    paths: Iterable[Path],
    *,
    validator: Callable[[FrozenProtocol, ExecutionBinding, Path], Validation],
    validator_sha256: str,
) -> dict:
    """Read explicit published directories only, without opening a store or DB."""
    _check_protocol(protocol)
    publications = []
    for path in paths:
        path = Path(path)
        manifest = read_json(path / "manifest.json")
        binding = ExecutionBinding.from_dict(manifest["binding"])
        publication = read_publication(
            path,
            protocol,
            binding,
            validator=validator,
            validator_sha256=validator_sha256,
        )
        publications.append((binding, publication))
    return score_publications(protocol, publications)
