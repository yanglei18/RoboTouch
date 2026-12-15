"""Publication write descriptions and acknowledgement rules.

BatchController owns dispatch, Futures, capacity and all state changes. These
helpers describe the same ledger operations for local and remote execution;
they neither send RPCs nor create a scheduler or retry a scientific attempt.
"""

from __future__ import annotations

import errno
import time

from robotactile.artifacts import PublishedAttempt
from robotactile.ledger import LeaseConflict
from robotactile.publisher import PublishOutcome
from robotactile.results import CleanupReceipt, ExecutionBinding
from robotactile.retry import RetryPolicy

LedgerCall = tuple[str, tuple, dict]


def commit_calls(
    binding: ExecutionBinding,
    receipt: CleanupReceipt,
    published: PublishedAttempt,
    retry: RetryPolicy,
) -> tuple[LedgerCall, LedgerCall]:
    """Record the package before reconciling its original cleanup receipt."""
    return (
        (
            "record_publication",
            (binding,),
            {
                "package_sha256": published.package_sha256,
                "validator_sha256": published.validator_sha256,
                "results": published.results,
                "failure": published.failure,
            },
        ),
        (
            "reconcile",
            (binding, receipt),
            {
                "results": published.results,
                "failure": published.failure,
                "retry": retry,
            },
        ),
    )


def error_call(
    binding: ExecutionBinding, outcome: PublishOutcome, failure_count: int
) -> LedgerCall:
    """Keep the existing bounded publication-only recovery policy.

    The caller retains this exact call on a lost ACK, including its timestamp.
    Capacity waits do not increment failure_count; other transient errors get
    the existing single publication retry. Neither path starts a rollout.
    """
    capacity = outcome.error_type == "CapacityBlocked"
    transient = outcome.error_type in {
        "TimeoutError", "ConnectionError", "BlockingIOError",
        "InterruptedError", "PublisherExited",
    } or outcome.error_errno in {errno.EAGAIN, errno.EINTR, errno.ESTALE}
    retry_after = (
        time.time() + 30 if capacity
        else time.time() + 1 if transient and failure_count < 1
        else None
    )
    return (
        "publication_error",
        (binding, outcome.error),
        {"retry_after": retry_after, "count_failure": not capacity},
    )


def acknowledged(item: dict, kind: str, call: LedgerCall, prior_count: int) -> bool:
    """Resolve an uncertain error/retry write using the caller's fresh outbox.

    Commit ACK recovery uses terminal ledger attempts instead. Do not infer it
    from disappearance, elapsed time, an empty GPU, or an arbitrary new counter.
    """
    if kind != "error":
        return item["status"] != "retry_wait"
    kwargs = call[2]
    if (
        item["error"] == call[1][1]
        and item["retry_after"] == kwargs["retry_after"]
        and item.get("failure_count", 0) == prior_count + int(kwargs["count_failure"])
        and item["status"] == ("blocked" if kwargs["retry_after"] is None else "retry_wait")
    ):
        return True
    if item.get("failure_count", 0) != prior_count:
        raise LeaseConflict("publication error acknowledgement is ambiguous")
    return False
