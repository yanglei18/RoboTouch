"""Read-only controller reports over existing ledger and node snapshots.

The caller retains the transaction, cached queue view and snapshot ordering.
These projections may read the ledger and clock; they never probe workers,
change lifecycle state, or grant recovery authority.
"""

from __future__ import annotations

import time
from typing import TYPE_CHECKING

from robotactile.controller_status import completion_state
from robotactile.ledger import Ledger
from robotactile.results import CleanupReceipt

if TYPE_CHECKING:
    from robotactile.controller import BatchController


def attempt_status(self: BatchController, ledger: Ledger, node: dict) -> list[dict]:
    """Project existing authorities; never inspect workers or revalidate packages."""
    planned = {job.binding.sha256: job for job in self.jobs}
    executions = {
        record["owner"]["binding_sha256"]: record for record in node["executions"]
    }
    publications = {
        item["binding"].sha256: item["status"] for item in ledger.publication_jobs()
    }
    status = []
    for attempt in ledger.attempts():
        binding = attempt["binding"]
        job = planned.get(binding.sha256)
        if job is None:
            continue
        record = executions.get(binding.sha256, {})
        receipt = record.get("receipt")
        status.append(
            {
                "attempt_id": attempt["id"],
                "binding_sha256": binding.sha256,
                "model": binding.key.model,
                "task": binding.key.task,
                "seed": binding.key.seed,
                "gpu_uuid": job.gpu_uuid,
                "state": attempt["state"],
                "publication_status": publications.get(binding.sha256),
                "protocol_sha256": binding.key.protocol_sha256,
                "execution_state": (
                    "running"
                    if (record.get("unit_state") or {}).get("active")
                    else "launching"
                    if record.get("launch_requested")
                    and not record.get("launch_closed")
                    else "assigned"
                    if attempt["state"] == "running"
                    else attempt["state"]
                ),
                "failure": attempt["failure"],
                "last_stage": record.get("stage"),
                "unit_state": record.get("unit_state"),
                "unit_observed_at_unix": record.get("unit_observed_at_unix"),
                "supervisor_reason": record.get("reason"),
                "cleanup_verified": CleanupReceipt.from_dict(receipt).verified
                if receipt
                else None,
                "cleanup": self._cleanup_status(record, node),
            }
        )
    return status

def cleanup_status(self: BatchController, record: dict, node: dict) -> dict | None:
    """Explain the existing receipt and recovery budget; never probe or release."""
    raw = record.get("receipt")
    if raw is None:
        return None
    receipt = CleanupReceipt.from_dict(raw)
    blockers = [
        name
        for name in (
            "launch_closed",
            "unit_stopped",
            "descendants_empty",
            "gpu_clients_absent",
        )
        if getattr(receipt, name) is not True
    ]
    if receipt.probe_error:
        blockers.append("probe_error")
    device = next(
        (d for d in node["devices"] if d["uuid"] == receipt.owner.gpu_uuid), {}
    )
    observation = device.get("observation") or {}
    if (
        observation.get("binding_sha256") != receipt.owner.binding_sha256
        or observation.get("generation") != receipt.owner.generation
        or observation.get("boot_id") != receipt.owner.boot_id
    ):
        observation = {}
    exhausted = (
        not receipt.verified
        and device.get("current") == receipt.owner.binding_sha256
        and receipt.owner.gpu_uuid
        in node["admission"]["recovery_exhausted_gpu_uuids"]
    )
    retry_at, _ = self._cleanup_rechecks.get(receipt.owner.sha256, (0.0, 1.0))
    return {
        "observed_at_unix": receipt.observed_at,
        "blockers": blockers,
        "gpu_clients_absent": receipt.gpu_clients_absent,
        "gpu_healthy": receipt.gpu_healthy,
        "probe_error": receipt.probe_error,
        "recovery_deadline_unix": observation.get("recovery_deadline_unix"),
        "recovery_exhausted": exhausted,
        "probe_sequence": observation.get("probe_sequence"),
        "next_recheck_at_unix": time.time() + max(0, retry_at - time.monotonic())
        if not receipt.verified and not exhausted
        else None,
    }

def completion(self: BatchController, ledger: Ledger, node: dict) -> dict:
    """Project the finite plan from existing authorities, never GPU idleness."""
    if self.queue_ledger is not None:
        batch = self.queue_ledger.completion()
        local = {job.binding.sha256: job.binding.attempt_id for job in self.jobs}
        unresolved = set(batch["unresolved_attempts"])
        for record in node["executions"]:
            binding = record["owner"]["binding_sha256"]
            if binding in local and (
                not record["launch_closed"]
                or not record["receipt"]
                or not CleanupReceipt.from_dict(record["receipt"]).verified
            ):
                unresolved.add(local[binding])
        for device in node["devices"]:
            if device["current"] in local and device["admission"] in {
                "quarantined",
                "boot_recheck",
            }:
                unresolved.add(local[device["current"]])
        return {
            **batch,
            "terminal": batch["terminal"] and not unresolved,
            "successful": batch["successful"] and not unresolved,
            "unresolved_attempts": sorted(unresolved),
        }
    groups = {job.binding.key for job in self.jobs}
    attempts = [a for a in ledger.attempts() if a["binding"].key in groups]
    latest = {a["binding"].key: a for a in attempts}
    publications = {p["binding"].attempt_id: p for p in ledger.publication_jobs()}
    used = {a["id"] for a in attempts}
    remaining = {
        job.binding.key for job in self.jobs if job.binding.attempt_id not in used
    }
    missing = set(ledger.missing())
    counts: dict[str, int] = {}
    for key in groups:
        previous = latest.get(key)
        state = (
            "accepted"
            if key not in missing
            else previous["state"]
            if previous
            else "pending"
        )
        state = completion_state(
            state,
            publication_status=publications.get(previous["id"], {}).get("status")
            if previous
            else None,
            retry_pending=key in remaining,
        )
        counts[state] = counts.get(state, 0) + 1

    unresolved = {
        a["id"]
        for a in attempts
        if a["state"] in {"running", "fenced"}
        or (
            a["state"] == "finalizing"
            and publications[a["id"]]["status"] != "blocked"
        )
    }
    planned = {job.binding.sha256: job.binding.attempt_id for job in self.jobs}
    for record in node["executions"]:
        attempt = planned.get(record["owner"]["binding_sha256"])
        if attempt is not None and (
            not record["launch_closed"]
            or record["receipt"] is None
            or not CleanupReceipt.from_dict(record["receipt"]).verified
        ):
            unresolved.add(attempt)
    # A later explicit health refresh may clear quarantine without rewriting
    # the historical receipt. Do not fence unrelated/newer device owners.
    for device in node["devices"]:
        if (
            device["admission"] in {"quarantined", "boot_recheck"}
            and device["current"] in planned
        ):
            unresolved.add(planned[device["current"]])
    terminal = not unresolved and set(counts) <= {
        "accepted",
        "blocked",
        "exhausted",
        "publication_blocked",
    }
    return {
        "terminal": terminal,
        "successful": terminal and counts.get("accepted", 0) == len(groups),
        "planned_groups": len(groups),
        "accepted_groups": counts.get("accepted", 0),
        "group_states": counts,
        "unresolved_attempts": sorted(unresolved),
    }
