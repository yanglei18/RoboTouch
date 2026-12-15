"""Shared completion rules for controller reports and coordinator handoff."""

from collections.abc import Mapping
from typing import Any


def completion_state(
    state: str, *, publication_status: str | None = None, retry_pending: bool = False
) -> str:
    """Project durable attempt facts; this never authorizes another attempt."""
    if state == "finalizing" and publication_status == "blocked":
        return "publication_blocked"
    if state == "retryable" and not retry_pending:
        return "exhausted"
    return state


def work_drained(status: Mapping[str, Any]) -> bool:
    """Result acceptance, pending control work and physical cleanup must agree.

    Legacy reports may omit the plural publication fields. Telemetry freshness
    is independent of this retained completion evidence.
    """
    batch = status.get("batch", {})
    publication = status.get("publication", {})
    return (
        batch.get("terminal") is True
        and not batch.get("unresolved_attempts")
        and not status.get("inflight_gpu_uuids")
        and not status.get("pending_gpu_uuids")
        and status.get("coordinator_available", True) is True
        and not status.get("status_refresh_error")
        and not publication.get("inflight_attempt_id")
        and not publication.get("inflight_attempt_ids")
        and not publication.get("pending_commit_attempt_ids")
        and all(
            (
                attempt.get("state", attempt.get("execution_state"))
                in {"accepted", "blocked", "retryable", "exhausted", "revoked"}
                or (
                    attempt.get("state") == "finalizing"
                    and attempt.get("publication_status") == "blocked"
                )
            )
            and (
                attempt.get("cleanup_verified") is True
                or attempt.get("state") == "revoked"
                and attempt.get("unit_state") is None
                and attempt.get("cleanup") is None
            )
            and not (attempt.get("unit_state") or {}).get("active")
            for attempt in status.get("attempts", [])
        )
    )


def terminal_ready(status: Mapping[str, Any]) -> bool:
    """A stopped report additionally confirms publisher process shutdown."""
    return (
        work_drained(status)
        and status.get("publication", {}).get("workers_closed", True) is True
    )
