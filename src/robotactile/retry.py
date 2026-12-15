"""Bounded retry decisions consume stable codes, never parse human log strings."""

import math
import re
from dataclasses import dataclass

from robotactile.results import Failure, FailureKind


@dataclass(frozen=True)
class QueueRecoveryPolicy:
    """Scheduling-only policy, separate from immutable scientific plans.

    Except allowlisted worker_incomplete, deterministic failures require an
    exact old-attempt/code authorization. Protocol outcomes do not retry by
    default. An explicit operator-interruption opt-in permits only published
    condition_artifact_missing with the exact old-attempt/code authorization;
    the caller must establish that interruption's operator provenance. Ledger
    publication, cleanup, health, latest-attempt and repetition gates still apply.
    """

    enabled: bool = False
    max_attempts: int = 3
    base_delay_s: float = 30.0
    retryable_codes: frozenset[str] = frozenset(
        {
            "transport_unavailable",
            "worker_lost",
            "storage_exhausted",
            "worker_incomplete",
            "reset_timeout",
        }
    )
    allow_authorized_operator_interruptions: bool = False

    def __post_init__(self) -> None:
        if type(self.enabled) is not bool:
            raise ValueError("enabled must be boolean")
        if type(self.allow_authorized_operator_interruptions) is not bool:
            raise ValueError("allow_authorized_operator_interruptions must be boolean")
        if type(self.max_attempts) is not int or not 1 <= self.max_attempts <= 10:
            raise ValueError("queue recovery permits 1..10 total attempts")
        if (
            type(self.base_delay_s) not in (int, float)
            or not math.isfinite(self.base_delay_s)
            or self.base_delay_s < 0
        ):
            raise ValueError("finite nonnegative recovery delay required")
        if not isinstance(self.retryable_codes, frozenset) or any(
            not isinstance(code, str) or re.fullmatch(r"[a-z][a-z0-9_]*", code) is None
            for code in self.retryable_codes
        ):
            raise ValueError("explicit stable recovery codes required")

    def delay(
        self, failure: Failure, attempts: int, *, authorized_code: str | None = None,
        operator_authorized: bool = False,
        authorized_next_attempt: int | None = None,
    ) -> float | None:
        if not self.enabled or attempts >= self.max_attempts:
            return None
        allowed = (
            operator_authorized
            and failure.code in {
                "condition_artifact_missing", "worker_incomplete",
                "reset_timeout", "episode_execution_error",
            }
            and failure.kind in {
                FailureKind.TRANSIENT, FailureKind.DETERMINISTIC, FailureKind.PROTOCOL,
            }
        ) or (
            operator_authorized
            and failure.code == "worker_lost"
            and failure.kind is FailureKind.TRANSIENT
            and type(authorized_next_attempt) is int
            and 2 <= authorized_next_attempt <= 10
            and authorized_next_attempt == attempts + 1
        ) or (
            operator_authorized
            and failure.code == "unhandled_execution_error"
            and failure.kind is FailureKind.DETERMINISTIC
            and type(authorized_next_attempt) is int
            and 2 <= authorized_next_attempt <= 10
            and authorized_next_attempt == attempts + 1
        ) or (
            failure.kind is FailureKind.TRANSIENT
            and failure.code in self.retryable_codes
        ) or (
            failure.kind is FailureKind.DETERMINISTIC
            and (
                failure.code == authorized_code
                or (
                    failure.code == "worker_incomplete"
                    and failure.code in self.retryable_codes
                )
            )
        ) or (
            self.allow_authorized_operator_interruptions
            and failure.kind is FailureKind.PROTOCOL
            and failure.code == "condition_artifact_missing"
            and authorized_code == failure.code
        )
        return self.base_delay_s * (2 ** (attempts - 1)) if allowed else None


@dataclass(frozen=True)
class RetryPolicy:
    max_attempts: int = 3
    base_delay_s: float = 30.0
    retryable_codes: frozenset[str] = frozenset(
        {"transport_unavailable", "worker_lost"}
    )

    def __post_init__(self) -> None:
        if type(self.max_attempts) is not int or self.max_attempts < 1:
            raise ValueError("max_attempts must be positive")
        if not 0 <= self.base_delay_s < float("inf"):
            raise ValueError("retry delay must be finite and nonnegative")

    def delay(
        self, failure: Failure, attempts: int, *, cleanup_confirmed: bool
    ) -> float | None:
        if attempts < 1:
            raise ValueError("attempt count is one-based")
        if (
            not cleanup_confirmed
            or attempts >= self.max_attempts
            or failure.kind is not FailureKind.TRANSIENT
            or failure.code not in self.retryable_codes
        ):
            return None
        return self.base_delay_s * (2 ** (attempts - 1))
