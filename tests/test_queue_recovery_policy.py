"""Explicit operator-interruption admission without rewriting failure evidence."""

from dataclasses import asdict

import pytest

from robotactile.results import Failure, FailureKind
from robotactile.retry import QueueRecoveryPolicy, RetryPolicy

MISSING = Failure("condition_artifact_missing", FailureKind.PROTOCOL)


def test_default_policy_never_retries_protocol_even_with_code_authorization():
    policy = QueueRecoveryPolicy(enabled=True)
    assert policy.allow_authorized_operator_interruptions is False
    assert policy.delay(MISSING, 1, authorized_code=MISSING.code) is None


@pytest.mark.parametrize("enabled", [False, True])
@pytest.mark.parametrize("opt_in", [False, True])
@pytest.mark.parametrize("authorization", [None, "worker_incomplete", MISSING.code])
def test_operator_interruption_requires_all_explicit_gates(enabled, opt_in, authorization):
    policy = QueueRecoveryPolicy(
        enabled=enabled, base_delay_s=7,
        allow_authorized_operator_interruptions=opt_in,
    )
    expected = 7 if enabled and opt_in and authorization == MISSING.code else None
    assert policy.delay(MISSING, 1, authorized_code=authorization) == expected


@pytest.mark.parametrize("code,kind", [
    ("input_evidence_missing", FailureKind.PROTOCOL),
    ("native_step_continuity", FailureKind.PROTOCOL),
    ("condition_artifact_missing", FailureKind.CLEANUP),
    ("condition_artifact_missing", FailureKind.TRANSIENT),
])
def test_opt_in_does_not_generalize_to_other_protocol_failures_or_kinds(code, kind):
    policy = QueueRecoveryPolicy(enabled=True, allow_authorized_operator_interruptions=True)
    assert policy.delay(Failure(code, kind), 1, authorized_code=code) is None


@pytest.mark.parametrize("attempts,expected", [(1, 7), (2, 14), (3, None), (4, None)])
def test_operator_retry_preserves_bounded_attempt_budget(attempts, expected):
    policy = QueueRecoveryPolicy(
        enabled=True, max_attempts=3, base_delay_s=7,
        allow_authorized_operator_interruptions=True,
    )
    before = asdict(MISSING)
    assert policy.delay(MISSING, attempts, authorized_code=MISSING.code) == expected
    assert asdict(MISSING) == before


@pytest.mark.parametrize("value", [None, 0, 1, "true", [], {}])
def test_operator_opt_in_requires_a_real_boolean(value):
    with pytest.raises(ValueError, match="must be boolean"):
        QueueRecoveryPolicy(allow_authorized_operator_interruptions=value)


def test_protocol_allowlist_alone_cannot_authorize_interruption():
    policy = QueueRecoveryPolicy(
        enabled=True, retryable_codes=frozenset({MISSING.code}),
        allow_authorized_operator_interruptions=True,
    )
    assert policy.delay(MISSING, 1) is None


def test_policy_serialization_retains_explicit_opt_in_and_legacy_default():
    policy = QueueRecoveryPolicy(enabled=True, allow_authorized_operator_interruptions=True)
    document = asdict(policy)
    assert document["allow_authorized_operator_interruptions"] is True
    assert QueueRecoveryPolicy(**document) == policy
    document.pop("allow_authorized_operator_interruptions")
    assert not QueueRecoveryPolicy(**document).allow_authorized_operator_interruptions


def test_existing_retry_classes_remain_unchanged():
    queue = QueueRecoveryPolicy(enabled=True)
    transient = Failure("transport_unavailable", FailureKind.TRANSIENT)
    deterministic = Failure("worker_incomplete", FailureKind.DETERMINISTIC)
    assert queue.delay(transient, 1) == 30
    assert queue.delay(deterministic, 1) == 30
    assert RetryPolicy().delay(MISSING, 1, cleanup_confirmed=True) is None
