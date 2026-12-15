"""Small read-only engineering projection of existing accepted Ledger facts.

No payload reads, result registration, model imports or scientific revalidation.
Coverage and paired eligibility remain separate from recorded success.
"""

from __future__ import annotations

import json
import sqlite3
import time
from collections import Counter
from contextlib import closing
from pathlib import Path

_OUTCOMES = {
    "success",
    "task_failure",
    "timeout",
    "early_stop",
    "policy_invalid_action",
    "crash",
    "unsupported",
}


def _eligible(result: dict) -> bool:
    return (
        result["execution"] == "completed"
        and result["outcome"] not in {"crash", "unsupported"}
        and result["observation_count"] > 0
        and all(
            result[field]
            for field in ("score_eligible", "artifact_valid", "delivery_valid")
        )
    )


def _conditions(protocols: dict, identity: str) -> list[str]:
    catalog = protocols[identity]["conditions"]
    conditions = list(catalog) if isinstance(catalog, (dict, list)) else []
    if (
        not conditions
        or any(not isinstance(c, str) or not c for c in conditions)
        or len(set(conditions)) != len(conditions)
        or "Clean" not in conditions
    ):
        raise ValueError("missing or invalid exact-protocol condition catalog")
    return conditions


def read_recorded_metrics(
    path: Path, attempts: list[dict], protocols: dict, model: str,
    *, cohort_groups: list[dict] | None = None,
) -> dict:
    """Project only current runtime IDs/bindings with recorded acceptance/cleanup.

    `expected` is the supplied current cohort size per protocol/task, not all old
    seeds in a historical campaign. `eligible` is the same-seed Clean/condition
    paired denominator; unsupported/ineligible outcomes remain recorded separately.
    Unavailable evidence never becomes zero success or an empty accepted result.
    """
    observed = time.time()
    try:
        cohorts: dict[tuple[str, str], list[dict]] = {}
        selected = {}
        seen_ids, seen_groups, models = set(), set(), set()
        for attempt in attempts:
            identity, task = attempt["protocol_sha256"], attempt["task"]
            key = (identity, attempt["model"], task, attempt["seed"])
            if attempt["attempt_id"] in seen_ids or key in seen_groups:
                raise ValueError("duplicate current attempt or cohort group")
            seen_ids.add(attempt["attempt_id"])
            seen_groups.add(key)
            models.add(attempt["model"])
            _conditions(protocols, identity)
            cohorts.setdefault((identity, task), []).append(attempt)
            if attempt["execution_state"] == "accepted":
                if attempt.get("cleanup_verified") is not True:
                    raise ValueError("current accepted attempt lacks verified cleanup")
                selected[attempt["attempt_id"]] = attempt
        if len(models) > 1:
            raise ValueError("recorded metrics must bind a single model")
        if cohort_groups is not None:
            cohorts = _frozen_cohorts(cohort_groups, attempts, protocols)
        # mode=ro neither creates an absent database nor changes journal/schema.
        with closing(
            sqlite3.connect(
                Path(path).resolve().as_uri() + "?mode=ro", uri=True, timeout=0.25
            )
        ) as db:
            db.row_factory = sqlite3.Row
            db.execute("BEGIN")
            rows = []
            if selected:
                placeholders = ",".join("?" for _ in selected)
                rows = db.execute(
                    "SELECT a.id,a.binding,a.binding_hash,a.protocol,a.state,p.results,p.package_sha256 "
                    "FROM accepted k JOIN attempts a ON a.id=k.attempt_id "
                    "AND a.protocol=k.protocol AND a.group_key=k.group_key "
                    "JOIN publications p ON p.attempt_id=a.id "
                    f"WHERE a.id IN ({placeholders})",
                    tuple(selected),
                ).fetchall()
        if len(rows) != len(selected) or len({r["id"] for r in rows}) != len(rows):
            raise ValueError("missing or duplicate current accepted publication")
        recorded: dict[tuple[str, str], list[dict[str, dict]]] = {}
        outcomes: Counter[str] = Counter()
        for row in rows:
            attempt = selected[row["id"]]
            binding = json.loads(row["binding"])
            key = binding["key"]
            if (
                row["state"] != "accepted"
                or binding["attempt_id"] != attempt["attempt_id"]
                or row["binding_hash"] != attempt["binding_sha256"]
                or row["protocol"] != attempt["protocol_sha256"]
                or any(
                    key[field] != attempt[field]
                    for field in ("protocol_sha256", "model", "task", "seed")
                )
                or not isinstance(row["package_sha256"], str)
                or len(row["package_sha256"]) != 64
            ):
                raise ValueError(
                    "foreign accepted binding or missing published package"
                )
            conditions = _conditions(protocols, row["protocol"])
            results = json.loads(row["results"])
            if (
                not isinstance(results, list)
                or len(results) != len(conditions)
                or {r["condition"] for r in results} != set(conditions)
            ):
                raise ValueError("incomplete or duplicate accepted conditions")
            for result in results:
                if (
                    result["binding_sha256"] != attempt["binding_sha256"]
                    or result["outcome"] not in _OUTCOMES
                    or result["execution"]
                    not in {"completed", "crashed", "unsupported"}
                    or type(result["observation_count"]) is not int
                    or result["observation_count"] < 0
                    or any(
                        type(result[field]) is not bool
                        for field in (
                            "score_eligible",
                            "artifact_valid",
                            "delivery_valid",
                        )
                    )
                ):
                    raise ValueError(
                        "invalid or unknown recorded condition outcome/gates"
                    )
                outcomes[result["outcome"]] += 1
            recorded.setdefault((row["protocol"], key["task"]), []).append(
                {r["condition"]: r for r in results}
            )
        metrics = []
        for (identity, task), cohort in sorted(cohorts.items()):
            groups = recorded.get((identity, task), [])
            for condition in _conditions(protocols, identity):
                results = [group[condition] for group in groups]
                pairs = [
                    group
                    for group in groups
                    if _eligible(group["Clean"]) and _eligible(group[condition])
                ]
                success = sum(
                    group[condition]["outcome"] == "success" for group in pairs
                )
                clean_success = sum(
                    group["Clean"]["outcome"] == "success" for group in pairs
                )
                n = len(pairs)
                metrics.append(
                    {
                        "model": model,
                        "task": task,
                        "protocol_sha256": identity,
                        "condition": condition,
                        "condition_label": condition,
                        "completed": len(results),
                        "expected": len(cohort),
                        "success": success,
                        **({"clean_success": clean_success,
                            "seeds": sorted(a["seed"] for a in cohort),
                            "protocol_sha256s": [identity]}
                           if cohort_groups is not None else {}),
                        "eligible": n,
                        "success_rate": success / n if n else None,
                        "wilson95": None,
                        "delta_clean": (clean_success - success) / n if n else None,
                        "mean_observation_count": sum(
                            r["observation_count"] for r in results
                        )
                        / len(results)
                        if results
                        else None,
                        "outcomes": dict(Counter(r["outcome"] for r in results)),
                    }
                )
        projection = {
            "state": "current",
            "accepted_groups": len(rows),
            "recorded_conditions": sum(outcomes.values()),
            "eligible_conditions": sum(m["eligible"] for m in metrics),
            "successes": sum(m["success"] for m in metrics),
            "outcomes": dict(outcomes),
            "metrics": metrics,
            "errors": [],
            "observed_at_unix": observed,
        }
        if cohort_groups is not None:
            projection.update(
                protocol_metrics=metrics,
                metrics=_aggregate_cohort_metrics(metrics),
                aggregation_scope="frozen_campaign_task_condition",
                scope_label=("Descriptive task/condition summary for the current frozen cohort only. "
                             "The denominator counts completed, eligible Clean/condition pairs. "
                             "Seed protocols vary and random onset times are unnormalized. The summary does not imply a shared protocol."),
            )
        return projection
    except (OSError, sqlite3.Error, ValueError, TypeError, KeyError) as error:
        return {
            "state": "unavailable",
            "accepted_groups": None,
            "recorded_conditions": None,
            "eligible_conditions": None,
            "successes": None,
            "outcomes": None,
            "metrics": [],
            "errors": [str(error)],
            "observed_at_unix": observed,
        }


def _frozen_cohorts(
    groups: list[dict], attempts: list[dict], protocols: dict,
) -> dict[tuple[str, str], list[dict]]:
    """Validate explicit current-campaign membership before combining protocols."""
    fields = ("protocol_sha256", "model", "task", "seed")
    indexed, cohorts, catalogs = {}, {}, {}
    seeds, models = set(), set()
    for group in groups:
        key = group["key"]
        identity = tuple(key[field] for field in fields)
        seed_key = (key["task"], key["model"], key["seed"])
        if identity in indexed or seed_key in seeds:
            raise ValueError("duplicate frozen cohort group or task/model/seed")
        pending_queue = (group["evidence_scope"] == "current_queue"
                         and group["state"] == "pending" and group.get("attempt_id") is None)
        # Explicitly unselected members retain the frozen coverage denominator,
        # but supply no results. Any launched/accepted member still needs ledger evidence.
        unselected = (group["evidence_scope"] == "no_recorded_evidence"
                      and group["state"] == "unknown" and group.get("attempt_id") is None
                      and group.get("queued") is False and group.get("recorded_state") is None
                      and group.get("recovery_blocker") == "not_selected")
        if group["evidence_scope"] != "current_ledger" and not (pending_queue or unselected):
            raise ValueError("frozen cohort requires current_ledger evidence")
        catalog = set(_conditions(protocols, key["protocol_sha256"]))
        if key["task"] in catalogs and catalogs[key["task"]] != catalog:
            raise ValueError("inconsistent frozen cohort task condition catalog")
        catalogs[key["task"]] = catalog
        indexed[identity] = group
        seeds.add(seed_key)
        models.add(key["model"])
        cohorts.setdefault((key["protocol_sha256"], key["task"]), []).append(key)
    if len(models) > 1:
        raise ValueError("frozen cohort must bind a single model")
    present = set()
    for attempt in attempts:
        identity = tuple(attempt[field] for field in fields)
        if identity not in indexed:
            raise ValueError("runtime outside frozen cohort")
        group = indexed[identity]
        if group["evidence_scope"] != "current_ledger":
            raise ValueError("launched runtime requires current_ledger cohort evidence")
        accepted = attempt["execution_state"] == "accepted"
        if accepted != (group["state"] == "accepted") or (
            accepted and group["attempt_id"] != attempt["attempt_id"]
        ):
            raise ValueError("runtime acceptance disagrees with frozen cohort")
        present.add(identity)
    if any(group["state"] == "accepted" and identity not in present
           for identity, group in indexed.items()):
        raise ValueError("frozen cohort accepted group lacks current runtime")
    return cohorts


def _aggregate_cohort_metrics(metrics: list[dict]) -> list[dict]:
    grouped: dict[tuple[str, str], list[dict]] = {}
    for metric in metrics:
        grouped.setdefault((metric["task"], metric["condition"]), []).append(metric)
    result = []
    for key in sorted(grouped, key=lambda key: (key[0], key[1] != "Clean", key[1])):
        rows = grouped[key]
        counts = {field: sum(row[field] for row in rows) for field in
                  ("completed", "expected", "eligible", "success", "clean_success")}
        eligible, completed = counts["eligible"], counts["completed"]
        identities = sorted({row["protocol_sha256"] for row in rows})
        outcomes: Counter[str] = Counter()
        for row in rows:
            outcomes.update(row["outcomes"])
        result.append({
            **rows[0], **counts,
            "protocol_sha256": identities[0] if len(identities) == 1 else None,
            "protocol_sha256s": identities,
            "seeds": sorted(seed for row in rows for seed in row["seeds"]),
            "success_rate": counts["success"] / eligible if eligible else None,
            "delta_clean": (counts["clean_success"] - counts["success"]) / eligible
                           if eligible else None,
            "mean_observation_count": sum(
                row["mean_observation_count"] * row["completed"]
                for row in rows if row["completed"]
            ) / completed if completed else None,
            "outcomes": dict(outcomes),
        })
    return result
