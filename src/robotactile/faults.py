"""Stateful tactile delivery without a policy, simulator, or ledger.

Create one session per episode. Supply every clean observation in order, including
observations before fault onset and between policy queries. Batch delivery uses
the same session and retains the existing numerical and validation contracts.
"""

from collections.abc import Iterable
from typing import Protocol

from robotactile.kernel.closed_loop.delivery import (
    DeliveryFinalization,
    IdentityDeliverySession,
    OnlineFaultSession,
)
from robotactile.kernel.contracts import EvaluationRecord
from robotactile.kernel.manifests import FaultManifest
from robotactile.kernel.rest_references import RestReferenceBundle


class FaultSession(Protocol):
    """One episode's causal state; finalization seals further delivery."""

    def deliver(self, record: EvaluationRecord) -> EvaluationRecord: ...

    def finalize(self) -> DeliveryFinalization: ...


def open_fault(
    manifest: FaultManifest | None = None,
    *,
    rest_references: RestReferenceBundle | None = None,
) -> FaultSession:
    """Open fresh Clean or frozen-fault state; never reuse across episodes."""
    if manifest is None:
        return IdentityDeliverySession()
    return OnlineFaultSession(manifest, rest_references)


def apply_fault(
    records: Iterable[EvaluationRecord],
    manifest: FaultManifest | None = None,
    *,
    rest_references: RestReferenceBundle | None = None,
) -> DeliveryFinalization:
    """Consume an iterable once, in order, then validate the complete trace.

    Empty, non-dense, or mixed-episode streams are rejected by the same contracts
    as online delivery. Finalization is delivery evidence, not model/task success.
    """
    session = open_fault(manifest, rest_references=rest_references)
    for record in records:
        session.deliver(record)
    return session.finalize()
