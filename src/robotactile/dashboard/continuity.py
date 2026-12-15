"""Read-only display continuity across explicitly configured execution lineages."""

from __future__ import annotations

from collections import Counter
from copy import deepcopy

from .recorded_metrics import _aggregate_cohort_metrics


_KEY_FIELDS = ("protocol_sha256", "model", "task", "seed")
_LIVE_STATES = {"running", "fenced", "finalizing"}


def _key(group: dict) -> tuple:
    return tuple(group["key"][field] for field in _KEY_FIELDS)


def _accepted(snapshot: dict, *, current_only: bool = False) -> dict:
    return {
        _key(group): group.get("attempt_id")
        for group in snapshot["cohort"]["groups"]
        if group["state"] == "accepted"
        and (not current_only or group["evidence_scope"] == "current_ledger")
    }


def _merge_metrics(current: dict, histories: list[dict], groups: list[dict]) -> dict:
    """Combine aggregates only after proving their accepted sets are disjoint."""
    sources = [(snapshot, _accepted(snapshot)) for snapshot in histories]
    sources.append((current, _accepted(current, current_only=True)))
    try:
        if current.get("dashboard_metrics_scope") != "current_queue_only":
            raise ValueError("Continuation metrics must be scoped to current_queue_only")
        seen = set()
        projections = []
        for snapshot, accepted in sources:
            projection = snapshot.get("dashboard_recorded_metrics") or {}
            if (projection.get("state") != "current"
                    or projection.get("accepted_groups") != len(accepted)
                    or not isinstance(projection.get("protocol_metrics"), list)):
                raise ValueError("Source metrics are unavailable or their counts disagree with the accepted set")
            if seen.intersection(accepted):
                raise ValueError("Source accepted sets overlap. Aggregate metrics cannot be deduplicated by group")
            seen.update(accepted)
            projections.append(projection)
        if seen != {_key(group) for group in groups if group["state"] == "accepted"}:
            raise ValueError("Source metrics do not cover the merged accepted set")

        cohorts = {}
        for group in groups:
            key = group["key"]
            cohorts.setdefault((key["protocol_sha256"], key["task"]), []).append(key["seed"])
        rows = {}
        for projection in projections:
            local_keys = set()
            for row in projection["protocol_metrics"]:
                identity = (row["protocol_sha256"], row["task"], row["condition"])
                if identity in local_keys or identity[:2] not in cohorts:
                    raise ValueError("Metrics include a duplicate or out-of-cohort protocol/task/condition combination")
                local_keys.add(identity)
                if identity not in rows:
                    rows[identity] = {
                        **deepcopy(row), **{field: 0 for field in (
                            "completed", "eligible", "success", "clean_success")},
                        "outcomes": Counter(), "_observation_sum": 0.0,
                    }
                merged = rows[identity]
                for field in ("completed", "eligible", "success", "clean_success"):
                    count = row[field]
                    if type(count) is not int or count < 0:
                        raise ValueError("Missing or invalid metric counts")
                    merged[field] += count
                merged["outcomes"].update(row["outcomes"])
                if row["completed"]:
                    merged["_observation_sum"] += row["mean_observation_count"] * row["completed"]
        metrics = []
        for identity, row in sorted(rows.items()):
            seeds = sorted(cohorts[identity[:2]])
            completed, eligible = row["completed"], row["eligible"]
            observation_sum = row.pop("_observation_sum")
            row.update(
                expected=len(seeds), seeds=seeds, protocol_sha256s=[identity[0]],
                success_rate=row["success"] / eligible if eligible else None,
                delta_clean=(row["clean_success"] - row["success"]) / eligible if eligible else None,
                mean_observation_count=observation_sum / completed if completed else None,
                outcomes=dict(row["outcomes"]), wilson95=None,
            )
            metrics.append(row)
        outcomes = Counter()
        for projection in projections:
            outcomes.update(projection["outcomes"])
        return {
            "state": "current", "accepted_groups": len(seen),
            "recorded_conditions": sum(p["recorded_conditions"] for p in projections),
            "eligible_conditions": sum(p["eligible_conditions"] for p in projections),
            "successes": sum(p["successes"] for p in projections),
            "outcomes": dict(outcomes), "errors": [],
            "observed_at_unix": current.get("observed_at_unix"),
            "protocol_metrics": metrics, "metrics": _aggregate_cohort_metrics(metrics),
            "aggregation_scope": "frozen_campaign_task_condition",
            "scope_label": "Recorded historical and continuation results for the same frozen cohort, merged after checking for duplicate groups. The denominator counts eligible Clean/condition pairs. Historical results do not indicate current activity.",
            "continuity_complete": True,
        }
    except (KeyError, ValueError, TypeError) as error:
        candidates = [snapshot.get("dashboard_recorded_metrics") or {} for snapshot in histories
                      if (snapshot.get("dashboard_recorded_metrics") or {}).get("accepted_groups")
                      == len(_accepted(snapshot))]
        candidates = [item for item in candidates if item.get("state") == "current"]
        recorded = deepcopy(max(candidates, key=lambda item: item.get("accepted_groups") or 0)) if candidates else {
            "state": "unavailable", "metrics": [], "accepted_groups": None,
        }
        recorded.update(
            continuity_complete=False,
            aggregation_scope="historical_recorded_only",
            scope_label="Historical results only. These metrics exclude new continuation results and do not cover all accepted groups in the merged set.",
            continuity_errors=[str(error)],
        )
        return recorded


def merge_continuation_snapshot(current: dict, histories: list[dict]) -> dict:
    """Return a display-only union; runtime and queue facts belong to current."""
    result = deepcopy(current)
    if not histories:
        return result
    indexed = {}
    accepted_attempts = {}
    protocols = {}
    historical_accepted = set()
    for snapshot in [*histories, current]:
        historical = snapshot is not current
        for identity, protocol in snapshot["protocols"].items():
            if identity in protocols and protocols[identity] != protocol:
                raise ValueError("continuity protocol catalog conflict")
            protocols[identity] = deepcopy(protocol)
        for original in snapshot["cohort"]["groups"]:
            key = _key(original)
            row = deepcopy(original)
            if row["state"] == "accepted":
                attempt = row.get("attempt_id")
                if not attempt:
                    raise ValueError("continuity accepted group lacks attempt identity")
                if key in accepted_attempts and accepted_attempts[key] != attempt:
                    raise ValueError("continuity accepted attempt conflict")
                accepted_attempts[key] = attempt
                if historical:
                    historical_accepted.add(key)
            elif key in accepted_attempts:
                # A pending-only execution cannot erase an already accepted fact.
                continue
            if historical:
                if row["state"] in _LIVE_STATES:
                    row["recorded_state"] = row.get("recorded_state") or row["state"]
                    row["state"] = "historical_unresolved"
                    row["recovery_blocker"] = "unresolved_original_owner"
                elif row["state"] == "unknown":
                    row["recovery_blocker"] = "not_in_continuation"
                row["evidence_scope"] = "historical_recorded"
            indexed[key] = row
    groups = list(indexed.values())
    counts = Counter(group["state"] for group in groups)
    cohort = result["cohort"]
    cohort.update(
        groups=groups, target_groups=len(groups), accepted_groups=counts["accepted"],
        missing_groups=len(groups) - counts["accepted"],
        complete=counts["accepted"] == len(groups), group_states=dict(counts),
        recovery_blockers=dict(Counter(group["recovery_blocker"] for group in groups
                                       if group.get("recovery_blocker"))),
        failure_codes=dict(Counter(group["failure"]["code"] for group in groups
                                   if (group.get("failure") or {}).get("code"))),
    )
    result["protocols"] = protocols
    result["historical_excluded"] = sum(
        group.get("recovery_blocker") == "not_in_continuation" for group in groups)
    cohort["historical_sources"] = [
        *cohort.get("historical_sources", []),
        *({"source_lineage": snapshot.get("lineage"),
           "captured_at_unix": snapshot.get("observed_at_unix"),
           "scope": "display_only_history"} for snapshot in histories),
    ]
    diagnostics = {}
    for snapshot in [*histories, current]:
        bindings = {group["attempt_id"]: _key(group) for group in snapshot["cohort"]["groups"]
                    if group.get("attempt_id")}
        for diagnostic in (snapshot.get("dashboard_failure_diagnostics") or {}).get("rows", []):
            attempt = diagnostic.get("attempt_id")
            key = bindings.get(attempt)
            selected = indexed.get(key)
            if (selected and selected.get("attempt_id") == attempt
                    and selected["state"] != "accepted"):
                diagnostics[key] = {**deepcopy(diagnostic), "state": selected["state"]}
    result["dashboard_failure_diagnostics"] = {
        **deepcopy(current.get("dashboard_failure_diagnostics") or {}),
        "rows": list(diagnostics.values()),
    }
    result["dashboard_recorded_metrics"] = _merge_metrics(current, histories, groups)
    result["dashboard_continuity"] = {
        "historical_accepted": len(historical_accepted),
        "current_queue_accepted": current["batch"]["accepted_groups"],
        "combined_accepted": counts["accepted"], "target_groups": len(groups),
        "source_lineages": list(dict.fromkeys(
            snapshot.get("lineage") or (snapshot.get("dashboard_projection") or {}).get("source_lineage")
            for snapshot in [*histories, current]
            if snapshot.get("lineage") or (snapshot.get("dashboard_projection") or {}).get("source_lineage")
        )),
        "scope_label": "Historical accepted groups and the pending-only continuation of the same frozen batch are merged by group. Live status covers only the current continuation and excludes unresolved historical groups.",
        "display_only": True,
    }
    return result
