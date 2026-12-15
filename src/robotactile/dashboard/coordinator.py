"""Read-only bridge from coordinator snapshots to the existing dashboard UI.

This adapter has no model, launcher or ledger imports. Engineering delivery
counts stay in their own campaign; neither historical nor formal scores are
inferred from them.
"""

from __future__ import annotations

import json
import math
import sqlite3
import threading
import time
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from robotactile.failure_diagnostics import classify_noise_failure


class CoordinatorSnapshotStore:
    def __init__(
        self, path: Path, *, integration: str, model: str, workspace_id: str,
        campaign_id: str, current: bool = True,
        execution_progress=None,
        ledger_path: Path | None = None,
        metrics_scope: str = "protocol_task",
        remote_snapshot_command: list[str] | None = None,
        stale_after_s: float = 30,
        remote_refresh_seconds: float = 60,
        source_lineage: str | None = None,
        continuation_history: list[dict[str, Any]] | None = None,
    ) -> None:
        self.path = path
        self.integration = integration
        self.model = model
        self.workspace_id = workspace_id
        self.campaign_id = campaign_id
        # A campaign keeps its public identity across execution-only migrations.
        # The read source must still match the explicitly selected lineage.
        self.source_lineage = campaign_id if source_lineage is None else source_lineage
        if not isinstance(self.source_lineage, str) or not self.source_lineage.strip():
            raise ValueError("source lineage must be a nonempty string")
        self.current = current
        self.execution_progress = execution_progress
        self.ledger_path = ledger_path
        self.remote_snapshot = None
        if not 0 < stale_after_s < float("inf"):
            raise ValueError("snapshot stale interval must be finite and positive")
        self.stale_after_s = stale_after_s
        if remote_snapshot_command is not None:
            if ledger_path is not None:
                raise ValueError("remote summary monitoring must omit local ledger_path")
            from .remote_snapshot import SnapshotPull

            self.remote_snapshot = SnapshotPull(
                path, self.source_lineage, remote_snapshot_command,
                refresh_seconds=remote_refresh_seconds,
            )
        if metrics_scope not in {"protocol_task", "frozen_cohort_task"}:
            raise ValueError("unsupported coordinator metrics_scope")
        self.metrics_scope = metrics_scope
        self._last: dict[str, Any] | None = None
        self._rollout_source_timestamp: float | None = None
        self._rollout_source_seen_at: float | None = None
        self._lock = threading.Lock()
        self._continuation_history: list[dict[str, Any]] = []
        self._last_joined: dict[str, Any] | None = None
        for source in continuation_history or []:
            history_store = CoordinatorSnapshotStore(
                Path(source["path"]), integration=integration, model=model,
                workspace_id=workspace_id, campaign_id=campaign_id, current=False,
                source_lineage=source["source_lineage"],
            )
            history, error = history_store._read()
            if error or history is None:
                raise ValueError(f"continuation history unavailable: {error}")
            self._continuation_history.append(history)

    def _read(self) -> tuple[dict[str, Any] | None, str | None]:
        with self._lock:
            try:
                mirror_error = self.remote_snapshot.refresh() if self.remote_snapshot else None
                value = json.loads(self.path.read_text(encoding="utf-8"))
                if (not isinstance(value, dict)
                        or value.get("schema") != "robotactile.campaign-status.v1"
                        or value.get("lineage") != self.source_lineage):
                    raise ValueError("coordinator snapshot schema/campaign mismatch")
                timestamp = value.get("observed_at_unix")
                if type(timestamp) not in (int, float) or not math.isfinite(timestamp):
                    raise ValueError("coordinator snapshot timestamp is invalid")
                batch = value.get("batch", {})
                accepted, planned = batch.get("accepted_groups"), batch.get("planned_groups")
                if (type(accepted) is not int or type(planned) is not int
                        or not 0 <= accepted <= planned
                        or not isinstance(batch.get("group_states"), dict)
                        or not isinstance(value.get("nodes"), dict)
                        or not isinstance(value.get("protocols"), dict)):
                    raise ValueError("coordinator snapshot progress is invalid")
                for node in value["nodes"].values():
                    for attempt in (node.get("snapshot") or {}).get("attempts", []):
                        if attempt.get("model") != self.integration:
                            raise ValueError("coordinator source must bind a single-model batch")
                cohort = value.get("cohort")
                if cohort is not None:
                    total, done = cohort.get("target_groups"), cohort.get("accepted_groups")
                    if (type(total) is not int or type(done) is not int or not 0 <= done <= total
                            or len(cohort.get("groups", [])) != total
                            or any(row["key"]["model"] != self.integration for row in cohort["groups"])
                            or len({(r["key"]["protocol_sha256"], r["key"]["model"], r["key"]["task"], r["key"]["seed"]) for r in cohort["groups"]}) != total
                            or done != sum(row["state"] == "accepted" for row in cohort["groups"])):
                        raise ValueError("coordinator cohort progress is invalid")
                lifecycle = value.get("lifecycle", {})
                if lifecycle.get("terminal_verified") is True:
                    stopped_at = lifecycle.get("stopped_at_unix")
                    if (batch.get("terminal") is not True or lifecycle.get("controller_state") != "stopped"
                            or lifecycle.get("outcome") != ("accepted" if batch.get("successful") else "blocked")
                            or type(stopped_at) not in (int, float) or not math.isfinite(stopped_at)):
                        raise ValueError("coordinator terminal lifecycle is invalid")
                self._last = value
                return value, mirror_error
            except (OSError, ValueError, TypeError, KeyError) as error:
                return self._last, str(error)

    def workspace(self, root: dict[str, Any]) -> dict[str, Any]:
        value, error = self._read()
        if value is not None and self._continuation_history:
            from .continuity import merge_continuation_snapshot

            try:
                value = merge_continuation_snapshot(value, self._continuation_history)
                self._last_joined = value
            except (ValueError, KeyError, TypeError) as exc:
                value = self._last_joined
                error = f"continuation display merge failed: {exc}"
        timestamp = value["observed_at_unix"] if value else None
        age = max(0.0, time.time() - timestamp) if timestamp is not None else None
        stale = bool(error or age is None or age > self.stale_after_s)
        batch = value["batch"] if value else {}
        lifecycle = value.get("lifecycle", {}) if value else {}
        stable_terminal = lifecycle.get("terminal_verified") is True
        nodes = value.get("nodes", {}) if value else {}
        cohort = value.get("cohort") if value else None
        current_attempt_ids = {
            (row["key"]["protocol_sha256"], row["key"]["model"],
             row["key"]["task"], row["key"]["seed"]): row.get("attempt_id")
            for row in cohort["groups"]
        } if cohort is not None else None
        # The central cohort selects the attempt, not node iteration order.
        # Old revoked reports may remain on the previous host after a retry.
        attempts: dict[tuple[str, str, str, int], dict[str, Any]] = {}
        issues = [error] if error else []
        nodes_current = True
        for name, node in nodes.items():
            snapshot = node.get("snapshot") or {}
            if node.get("availability") != "current":
                nodes_current = False
                issues.append(f"{name} worker status is stale or unavailable. The current number of active GPUs is unknown.")
            for attempt in snapshot.get("attempts", []):
                key = (attempt.get("protocol_sha256"), attempt["model"], attempt["task"], attempt["seed"])
                if current_attempt_ids is not None and (
                    key not in current_attempt_ids
                    or attempt.get("attempt_id") != current_attempt_ids[key]
                ):
                    continue
                attempts[key] = {**attempt, "node": name}
        rows = list(attempts.values())
        runtime_rows = rows
        if cohort is not None:
            rows = [{**row["key"], **row, "execution_state": row["state"],
                     "last_stage": (attempts.get((row["key"]["protocol_sha256"], row["key"]["model"], row["key"]["task"], row["key"]["seed"])) or {}).get("last_stage")
                     if row["evidence_scope"] == "current_ledger" else None}
                    for row in cohort["groups"]]
        accepted = batch.get("accepted_groups")
        planned = batch.get("planned_groups")
        if cohort is not None:
            accepted, planned = cohort["accepted_groups"], cohort["target_groups"]
        conditions = value.get("protocols", {}) if value else {}
        failure_diagnostics = (value.get("dashboard_failure_diagnostics") if value else None)
        if not isinstance(failure_diagnostics, dict):
            failure_diagnostics = self._failure_diagnostics(rows, attempts)
        elif (self.path.parent / "attempt-failure-diagnostics.json").is_file():
            # Local evidence may explain an exported unknown, but cannot change
            # remote outcomes or displace an existing specific diagnosis.
            local = self._failure_diagnostics(rows, attempts)
            bound = {row["attempt_id"]: row for row in local["rows"]
                     if row["source"] == "attempt_sidecar" and row["category"] != "unknown"}
            merged = []
            for remote in failure_diagnostics.get("rows", []):
                item = bound.get(remote.get("attempt_id"))
                if (item and remote.get("category", "unknown") == "unknown"
                        and not any(condition.get("category", "unknown") != "unknown"
                                    for condition in remote.get("conditions", [])
                                    if isinstance(condition, dict))
                        and remote.get("task") == item["task"]
                        and remote.get("seed") == item["seed"]
                        and remote.get("state") != "accepted"):
                    explanation = {field: item[field] for field in (
                        "category", "label", "reason", "conditions", "evidence",
                        "execution_evidence", "sensor_input_evidence", "source",
                    )}
                    # Preserve any detailed execution/input evidence exported
                    # by the server, even when its overall category is unknown.
                    for field in ("evidence", "execution_evidence", "sensor_input_evidence"):
                        recorded = remote.get(field) or {}
                        if recorded.get("status") == "unknown":
                            explanation[field] = {**recorded, **item[field]}
                        else:
                            explanation[field] = {**item[field], **recorded}
                    remote = {**remote, **explanation}
                merged.append(remote)
            failure_diagnostics = {
                **failure_diagnostics, "rows": merged,
                "local_sidecar_error": local["sidecar_error"],
                "local_sidecar_path": local["path"],
            }

        def condition_count(selected: list[dict[str, Any]], expected: int | None) -> int | None:
            if expected is None or len(selected) != expected:
                return None
            catalogs = [conditions.get(row.get("protocol_sha256"), {}).get("conditions")
                        for row in selected]
            return sum(map(len, catalogs)) if all(isinstance(c, list) for c in catalogs) else None

        device_slots: dict[tuple[str, str], set[int]] = {}
        for name, node in nodes.items():
            for device in (node.get("snapshot") or {}).get("node", {}).get("devices", []):
                if isinstance(device, dict) and device.get("uuid"):
                    device_slots.setdefault((name, device["uuid"]), set()).add(device.get("slot", 0))
        from .rollout_activity import rollout_activity

        # Remote clocks may lead the laptop clock. Age this read-only mirror
        # locally; repeated exports of an unchanged source do not reset its age.
        activity_age = age
        if self.remote_snapshot is not None and timestamp is not None:
            try:
                received_at = min(time.time(), self.path.stat().st_mtime)
            except OSError:
                received_at = None
            if timestamp != self._rollout_source_timestamp:
                self._rollout_source_timestamp = timestamp
                self._rollout_source_seen_at = received_at
            activity_age = (max(0.0, time.time() - self._rollout_source_seen_at)
                            if self._rollout_source_seen_at is not None else None)
        activity, rollout_details = rollout_activity(
            nodes, runtime_rows, cohort, stale=stale, snapshot_age=age,
            threshold_s=min(self.stale_after_s, 90.0),
            source_timestamp=timestamp, received_age=activity_age,
        )
        activity["refresh_seconds"] = getattr(self.remote_snapshot, "refresh_seconds", None)
        runtime_slots = []
        for row in runtime_rows:
            if row.get("execution_state") not in {"assigned", "launching", "running", "finalizing", "fenced"} or not row.get("gpu_uuid"):
                continue
            node = nodes.get(row["node"], {})
            lane = ((node.get("snapshot") or {}).get("lanes") or {}).get(row.get("lane_key"), {})
            if lane.get("attempt_id") != row.get("attempt_id"):
                lane = {}
            available = node.get("availability") == "current" and not stale and not stable_terminal
            runtime_slots.append({
                **{field: row.get(field) for field in (
                    "node", "gpu_uuid", "lane_key", "slot", "attempt_id", "task", "seed",
                    "execution_state", "last_stage")},
                "phase": lane.get("phase") or row.get("last_stage"),
                "lane_state": lane.get("state"),
                "active": (row.get("unit_state") or {}).get("active") is True if available else None,
                "stale": not available,
                **rollout_details.get((row["node"], row.get("attempt_id")), {}),
            })

        progress = {
            "accepted_groups": accepted, "expected_groups": planned,
            "accepted_condition_artifacts": condition_count(
                [row for row in rows if row.get("execution_state") == "accepted"], accepted),
            "expected_condition_artifacts": condition_count(rows, planned),
            "active_lanes": sum(bool((row.get("unit_state") or {}).get("active")) for row in runtime_rows)
            if value and nodes_current and not stale and not stable_terminal else None,
            "blocked_units": sum(count for state, count in (cohort or batch).get("group_states", {}).items()
                                 if state in {"blocked", "failed", "quarantined"}) if value else None,
            "queue_blocked_units": sum(count for state, count in batch.get("group_states", {}).items()
                                       if state in {"blocked", "failed", "quarantined"}) if value else None,
            "historical_blocked_units": sum(
                row.get("evidence_scope") == "historical_recorded"
                and row.get("execution_state") in {"blocked", "failed", "quarantined"}
                for row in rows
            ) if value else None,
            "historical_excluded": value.get("historical_excluded") if value else None,
            "formal_results_added": value.get("formal_results_added") if value else None,
            "group_states": (cohort or batch).get("group_states", {}),
            "scope": "full_cohort" if cohort else "execution_queue",
            "queue_accepted_groups": batch.get("accepted_groups"),
            "queue_planned_groups": batch.get("planned_groups"),
            "queued_groups": batch.get("group_states", {}).get("pending", 0) if value else None,
            "gpu_capacity": len(device_slots) if value and nodes_current else None,
            "slot_capacity": sum(map(len, device_slots.values())) if value and nodes_current else None,
            "independent_slot_capacity": sum(len(slots) for slots in device_slots.values() if len(slots) > 1)
                                         if value and nodes_current else None,
            "queue_complete": batch.get("successful"),
            "cohort_complete": cohort.get("complete") if cohort else None,
            "recovery_blockers": cohort.get("recovery_blockers", {}) if cohort else {},
            "failure_codes": cohort.get("failure_codes", {}) if cohort else {},
            "historical_unresolved": cohort.get("group_states", {}).get("historical_unresolved", 0) if cohort else None,
            "accepted_live": None, "expected_live": None,
            "accepted_unsupported": None, "expected_unsupported": None,
        }
        tasks = []
        for task in sorted({row["task"] for row in rows}):
            task_rows = [row for row in rows if row["task"] == task]
            task_accepted = sum(row.get("execution_state") == "accepted" for row in task_rows)
            tasks.append({
                "task": task, "planned": len(task_rows), "eligible": task_accepted,
                "completed": sum(row.get("execution_state") in {"accepted", "failed", "blocked"}
                                 for row in task_rows), "success": None,
                "details": "；".join(f"seed {r['seed']} · {r.get('execution_state')} / {r.get('last_stage') or r.get('evidence_scope', 'recorded')}"
                                     + (f" · {r['recovery_blocker']}" if r.get('recovery_blocker') else "")
                                     + (f" · {r['failure'].get('code')}: {r['failure'].get('message')}" if r.get('failure') else "")
                                     for r in task_rows),
            })
        stale = bool(stale or error)
        # A verified terminal result does not expire with its last progress tick.
        # Transport failures and live telemetry still retain their own stale state.
        result_stale = bool(error or (stale and not stable_terminal))
        workspace = {
            "id": self.workspace_id, "integration_id": self.integration, "model": self.model,
            "campaign_id": self.campaign_id, "phase": "engineering_batch",
            "source_lineage": self.source_lineage,
            "continuation": value.get("dashboard_continuity") if value else None,
            "evidence_kind": "delivery_and_recorded_task_facts",
            "status": "blocked" if stable_terminal and lifecycle["outcome"] == "blocked"
            else "stale" if stale and not stable_terminal else "complete" if (cohort.get("complete") if cohort else batch.get("successful"))
            else "awaiting_recovery" if cohort and batch.get("terminal")
            else "blocked" if (progress["queue_blocked_units"]
                               if value and value.get("dashboard_continuity")
                               else progress["blocked_units"]) else "running",
            "manifest_status": "engineering", "generated_at":
            datetime.fromtimestamp(timestamp, timezone.utc).isoformat() if timestamp is not None else None,
            "stale": result_stale, "telemetry_stale": stale or not nodes_current or stable_terminal,
            "lifecycle": lifecycle, "error": error, "progress": progress,
            "runtime_slots": runtime_slots,
            "rollout_activity": activity,
            "failure_diagnostics": failure_diagnostics,
            "tasks": tasks, "metrics": [], "batch_metrics": [], "batches": [],
            "events": [], "issues": issues, "hosts": root.get("hosts", []),
            "gpu_sync": root.get("gpu_sync", {}),
            "capabilities": {"metrics": False, "fault_samples": False, "task_progress": True,
                             "model_scoped_runtime": False, "runtime_scope": "shared_with_explicit_assignments"},
            "source": "next_coordinator_snapshot_v1", "projection_path": str(self.path),
            "source_snapshot": {"availability": "unavailable" if value is None else "stale" if result_stale else "terminal" if stable_terminal else "current",
                                "age_s": age, "node_states": {name: node.get("availability") for name, node in nodes.items()},
                                "historical_sources": cohort.get("historical_sources", []) if cohort else []},
        }
        if error and value is None:
            workspace["progress"] = {}
        if self.execution_progress is not None and value is not None:
            workspace["execution_progress"] = self.execution_progress.get(
                runtime_rows, conditions, batch["planned_groups"])
        if self.ledger_path is not None and value is not None:
            from .recorded_metrics import (
                read_recorded_metrics,
            )

            if self.metrics_scope == "frozen_cohort_task":
                if cohort is None:
                    recorded = {"state": "unavailable", "metrics": [],
                                "errors": ["frozen-cohort metrics require current cohort membership"]}
                else:
                    recorded = read_recorded_metrics(
                        self.ledger_path, runtime_rows, conditions, self.model,
                        cohort_groups=cohort["groups"],
                    )
            else:
                recorded = read_recorded_metrics(self.ledger_path, runtime_rows, conditions, self.model)
            workspace["recorded_metrics"] = recorded
            workspace["metrics"] = recorded["metrics"]
            workspace["capabilities"]["metrics"] = recorded["state"] == "current"
        elif value is not None and isinstance(value.get("dashboard_recorded_metrics"), dict):
            recorded = dict(value["dashboard_recorded_metrics"])
            if result_stale:
                recorded["state"] = "stale"
            workspace["recorded_metrics"] = recorded
            workspace["metrics"] = recorded.get("metrics", [])
            workspace["capabilities"]["metrics"] = recorded.get("state") == "current" and not result_stale
        if self.remote_snapshot is not None and error:
            workspace.update(stale=True, telemetry_stale=True, status="stale")
        return workspace

    def _failure_diagnostics(
        self, rows: list[dict[str, Any]],
        attempts: dict[tuple[str, str, str, int], dict[str, Any]],
    ) -> dict[str, Any]:
        """Project small, attempt-bound diagnostics without changing acceptance."""
        path = self.path.parent / "attempt-failure-diagnostics.json"
        sidecar: dict[str, dict[str, Any]] = {}
        error = None
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if (not isinstance(data, dict)
                    or data.get("schema") != "robotactile.attempt-failure-diagnostics.v1"
                    or data.get("campaign_id") != self.campaign_id
                    or not isinstance(data.get("attempts"), list)):
                raise ValueError("diagnostic schema/campaign mismatch")
            for item in data["attempts"]:
                if (not isinstance(item, dict) or not isinstance(item.get("attempt_id"), str)
                        or item["attempt_id"] in sidecar
                        or not isinstance(item.get("conditions"), list)
                        or any(not isinstance(condition, dict) for condition in item["conditions"])
                        or not all(isinstance(item.get(field), str) for field in ("category", "label", "reason"))):
                    raise ValueError("invalid or duplicate diagnostic attempt")
                sidecar[item["attempt_id"]] = item
        except (OSError, ValueError, TypeError) as exc:
            sidecar = {}
            error = str(exc)
        selected = {row.get("attempt_id") for row in rows
                    if row.get("execution_state") != "accepted" and row.get("attempt_id")
                    and (row.get("failure") or row.get("execution_state") in {"failed", "blocked", "quarantined"})}
        ledger_bindings = {}
        if selected and self.ledger_path is not None:
            try:
                with closing(sqlite3.connect(
                    self.ledger_path.resolve().as_uri() + "?mode=ro", uri=True, timeout=0.25,
                )) as db:
                    placeholders = ",".join("?" for _ in selected)
                    ledger_bindings = dict(db.execute(
                        f"SELECT id,binding_hash FROM attempts WHERE id IN ({placeholders}) AND state != 'accepted'",
                        tuple(selected),
                    ).fetchall())
            except (OSError, sqlite3.Error) as exc:
                error = f"{error + '; ' if error else ''}diagnostic binding lookup: {exc}"
        failures = []
        for row in rows:
            if row.get("execution_state") == "accepted":
                continue
            failure = row.get("failure") or {}
            if not failure and row.get("execution_state") not in {"failed", "blocked", "quarantined"}:
                continue
            key = (row.get("protocol_sha256"), row.get("model"), row.get("task"), row.get("seed"))
            runtime = attempts.get(key, {})
            runtime_binding = (runtime.get("binding_sha256")
                               if runtime.get("attempt_id") == row.get("attempt_id") else None)
            binding = ledger_bindings.get(row.get("attempt_id")) or row.get("binding_sha256") or runtime_binding
            item = sidecar.get(row.get("attempt_id"), {})
            matched = bool(item and item.get("task") == row.get("task")
                           and item.get("seed") == row.get("seed")
                           and binding and item.get("binding_sha256") == binding)
            diagnosis = item if matched else {}
            source = "attempt_sidecar" if matched else "unknown"
            # New failures carry the same condition-level classification inline.
            details = failure.get("details") or []
            for detail in details if isinstance(details, (list, tuple)) else []:
                try:
                    candidate = json.loads(detail) if isinstance(detail, str) else detail
                except (ValueError, TypeError):
                    continue
                if (isinstance(candidate, dict)
                        and candidate.get("schema") == "robotactile.noise-failure-diagnostics.v1"
                        and isinstance(candidate.get("conditions"), list)
                        and all(isinstance(condition, dict) for condition in candidate["conditions"])
                        and all(isinstance(candidate.get(field), str) for field in ("category", "label", "reason"))):
                    # Inline codes take precedence; bound historical input and
                    # execution evidence remain available when details omit them.
                    diagnosis = {**diagnosis, **candidate}
                    source = "failure_details+attempt_sidecar" if matched else "failure_details"
                    break
            if not diagnosis and failure.get("code") == "condition_artifact_missing":
                diagnosis = classify_noise_failure([failure["code"]])
                source = "failure_code"
            failures.append({
                "task": row.get("task"), "seed": row.get("seed"),
                "attempt_id": row.get("attempt_id"), "state": row.get("execution_state"),
                "failure_code": failure.get("code"), "failure_message": failure.get("message"),
                "category": diagnosis.get("category", "unknown"),
                "label": diagnosis.get("label", "Unknown diagnosis"),
                "reason": diagnosis.get("reason", "No classification evidence is linked to the current attempt yet."),
                "conditions": diagnosis.get("conditions", []),
                "evidence": diagnosis.get("evidence", {}),
                "execution_evidence": diagnosis.get("execution_evidence", {}),
                "sensor_input_evidence": diagnosis.get("sensor_input_evidence", {}),
                "source": source,
                "recovery_blocker": row.get("recovery_blocker"),
            })
        return {"rows": failures, "sidecar_error": error, "path": str(path)}


def merge_coordinator_workspaces(
    payload: bytes, stores: tuple[CoordinatorSnapshotStore, ...],
) -> bytes:
    if not stores:
        return payload
    root = json.loads(payload)
    workspaces = root["model_workspaces"]
    for store in stores:
        incoming = store.workspace(root)
        prior = next((row for row in workspaces if row.get("integration_id") == store.integration), None)
        history = list(prior.get("campaigns") or [dict(prior, id=prior["campaign_id"])]) if prior else []
        history = [row for row in history if row.get("id") != store.campaign_id]
        if store.current:
            history = [dict(row, label="Historical · " + (row.get("label") or row["id"]).replace("\u5f53\u524d", "Former").replace("Current", "Former"))
                       for row in history]
        campaign = dict(incoming, id=store.campaign_id, label="Engineering batch · Current continuation" if store.current else "Engineering batch · Historical")
        if prior and not store.current:
            prior["campaigns"] = [*history, campaign]
            continue
        incoming["campaigns"] = [campaign, *history]
        incoming["default_campaign_id"] = store.campaign_id
        if prior:
            workspaces[workspaces.index(prior)] = incoming
        else:
            workspaces.append(incoming)
        if store.current:
            root["default_workspace_id"] = incoming["id"]
    return json.dumps(root, ensure_ascii=False, separators=(",", ":")).encode()
