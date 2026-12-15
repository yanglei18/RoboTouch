"""Read-only, evidence-bounded activity from already exported supervisor records."""

from __future__ import annotations

import math
import time


def _number(value):
    return type(value) in (int, float) and math.isfinite(value)


def rollout_activity(nodes, rows, cohort, *, stale, snapshot_age, threshold_s,
                     source_timestamp=None, received_age=None):
    """Return confirmed recent action activity, not process or queue occupancy.

    Monotonic clocks are compared only inside one node snapshot. No worker,
    protocol, queue, or result is changed by this presentation adapter.
    """
    live_states = {"running", "launching", "assigned", "finalizing", "fenced"}
    selected = [row for row in rows if row.get("execution_state") in live_states]
    details = {}
    per_node = []
    now = time.time()
    for name, node in nodes.items():
        node_rows = [row for row in selected if row.get("node") == name]
        snapshot = node.get("snapshot") or {}
        # An unused, unreachable historical node is not an unknown live lane.
        if not node_rows and (not snapshot or node.get("availability") != "current"):
            continue
        source_time = snapshot.get("observed_at_unix", node.get("source_timestamp"))
        if (_number(received_age) and _number(source_timestamp) and _number(source_time)):
            # Source-to-node lag uses the exported clocks, network/cache age
            # uses only local time. Never subtract a remote clock from a laptop.
            source_lag = max(0.0, source_timestamp - source_time)
            if _number(node.get("age_s")):
                source_lag = max(source_lag, node["age_s"])
            node_age = source_lag + received_age
        else:
            node_age = max(0.0, now - source_time) if _number(source_time) else None
        fresh = (not stale and node.get("availability") == "current"
                 and node_age is not None and node_age <= threshold_s)
        if not node_rows and not fresh:
            continue
        raw = snapshot.get("node") or {}
        health = raw.get("local_supervision") or {}
        clock_values = [item.get("observed_node_monotonic") for item in health.values()
                        if isinstance(item, dict) and _number(item.get("observed_node_monotonic"))]
        executions = raw.get("executions") or []
        # Progress can be consumed after a supervision observation. Both are
        # node-local monotonic timestamps; exclude records from another boot.
        same_boot = [record for record in executions
                     if raw.get("boot_id") is not None
                     and (record.get("owner") or {}).get("boot_id") == raw["boot_id"]
                     and (record.get("owner") or {}).get("node_id") == raw.get("node_id")]
        clock_values.extend(record["progress_at"] for record in same_boot
                            if _number(record.get("progress_at")) and record["progress_at"] >= 0)
        node_clock = max(clock_values) if clock_values else None
        counts = {key: 0 for key in ("active_count", "unknown_count", "initializing_count",
                                    "resetting_count", "finalizing_count")}
        for row in node_rows:
            matches = [record for record in executions
                       if (record.get("owner") or {}).get("binding_sha256") == row.get("binding_sha256")
                       and row.get("binding_sha256")
                       and (record.get("binding") or {}).get("attempt_id") == row.get("attempt_id")
                       and (record.get("owner") or {}).get("boot_id") == raw.get("boot_id")]
            record = matches[0] if len(matches) == 1 else {}
            stage = record.get("stage")
            progress_at = record.get("progress_at")
            progress_age = (max(0.0, node_clock - progress_at) + node_age
                            if node_clock is not None and _number(progress_at)
                            and node_age is not None and progress_at <= node_clock else None)
            status = "unknown"
            active = None
            if fresh and record:
                closed = any(record.get(key) is True for key in
                             ("launch_closed", "close_requested", "stop_requested"))
                if closed or row.get("execution_state") == "finalizing" or stage in {
                        "episode_finalized", "resource_close_started", "resource_close_finished"}:
                    status, active = "finalizing", False
                elif (record.get("unit_state") or {}).get("active") is True:
                    if stage in {"initializing_backend", "initializing_policy"}:
                        status, active = "initializing", False
                    elif stage in {"resetting_episode", "episode_reset"}:
                        status, active = "resetting", False
                    elif (progress_age is not None and progress_age <= threshold_s
                          and stage == "actions_committed"
                          and row.get("execution_state") == "running"):
                        status, active = "rollout", True
                elif (record.get("unit_state") or {}).get("stopped") is True:
                    status, active = "stopped", False
            key = {"rollout": "active_count", "initializing": "initializing_count",
                   "resetting": "resetting_count", "finalizing": "finalizing_count",
                   "unknown": "unknown_count"}.get(status)
            if key:
                counts[key] += 1
            details[(name, row.get("attempt_id"))] = {
                "rollout_active": active, "rollout_status": status,
                "rollout_progress_age_s": progress_age, "rollout_sequence": record.get("sequence"),
                # Worker condition is not exported by all deployed supervisors.
                "rollout_condition": record.get("condition"),
            }
        state = ("current" if fresh and not counts["unknown_count"] else
                 "partial" if fresh and counts["unknown_count"] else
                 "stale" if snapshot else "unavailable")
        per_node.append({"node": name, "state": state, **counts,
                         "gpu_uuids": sorted({device["uuid"] for device in raw.get("devices", [])
                                              if isinstance(device, dict) and device.get("uuid")}),
                         "active_count": counts["active_count"] if fresh else None,
                         "snapshot_age_s": node_age, "threshold_s": threshold_s,
                         "runtime_count": len(node_rows)})
    # A live central claim can outlive/miss its node report. Keep it unknown,
    # even if an unused historical node was excluded above.
    observed_ids = {row.get("attempt_id") for row in selected}
    missing = [row for row in (cohort or {}).get("groups", [])
               if row.get("evidence_scope") == "current_ledger"
               and row.get("state") in live_states
               and row.get("attempt_id") not in observed_ids]
    if missing:
        per_node.append({"node": "unreported_current_claims", "state": "unavailable",
                         "gpu_uuids": [],
                         "active_count": None, "unknown_count": len(missing),
                         "initializing_count": 0, "resetting_count": 0, "finalizing_count": 0,
                         "snapshot_age_s": None, "threshold_s": threshold_s,
                         "runtime_count": len(missing)})
    available = any(row["state"] in {"current", "partial"} for row in per_node)
    unknown = sum(row["unknown_count"] for row in per_node)
    incomplete = unknown > 0 or any(row["state"] not in {"current", "partial"} for row in per_node)
    state = ("partial" if available and incomplete else "current" if available else
             "stale" if nodes else "unavailable")
    return {
        "state": state,
        "active_count": sum(row["active_count"] or 0 for row in per_node) if available else None,
        "unknown_count": unknown,
        **{key: sum(row[key] for row in per_node) for key in
           ("initializing_count", "resetting_count", "finalizing_count")},
        "per_node": per_node, "snapshot_age_s": snapshot_age, "threshold_s": threshold_s,
        "progress_freshness_seconds": threshold_s, "source_age_seconds": received_age,
        "count_scope": "confirmed_recent_actions",
    }, details
