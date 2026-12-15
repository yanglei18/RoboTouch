"""The same observation-delivery boundary for every model and registered fault.

No success policy, model-specific normalization or simulator step synthesis lives
here. Model adapters retain their native transforms and action/commit cadence.
"""

from __future__ import annotations

from dataclasses import dataclass

from robotactile.faults import FaultSession, open_fault
from robotactile.input_evidence import (
    ForwardInput,
    QueryInputContext,
    query_input_scope,
)
from robotactile.kernel.closed_loop.delivery import DeliveryFinalization
from robotactile.kernel.contracts import (
    EvaluationRecord,
    canonical_hash,
)
from robotactile.kernel.manifests import FaultManifest
from robotactile.kernel.rest_references import RestReferenceBundle
from robotactile.model_support.closed_loop.contracts import (
    ActionPlan,
    PolicyEpisodeContext,
    PolicyExecution,
)
from robotactile.model_support.closed_loop.interfaces import ClosedLoopPolicy as Policy


@dataclass(frozen=True)
class InputReceipt:
    observation_index: int
    clean_observation_sha256: str
    delivered_observation_sha256: str
    evidence_level: str = "policy_boundary"

    @property
    def sha256(self) -> str:
        return canonical_hash(self)


class InferenceSession:
    """One condition/rollout; fresh fault state, no sharing of temporal history."""

    def __init__(
        self,
        policy: Policy,
        *,
        fault: FaultManifest | None = None,
        rest_references: RestReferenceBundle | None = None,
        owns_policy: bool = True,
        fault_session: FaultSession | None = None,
    ) -> None:
        self.policy = policy
        if fault_session is not None and (
            fault is not None or rest_references is not None
        ):
            raise ValueError("provide a fault session OR a manifest/rest bundle")
        self.delivery = (
            fault_session
            if fault_session is not None
            else open_fault(fault, rest_references=rest_references)
        )
        self._receipts: list[InputReceipt] = []
        self._forward_inputs: list[ForwardInput] = []
        self._started = False
        self._closed = False
        self._owns_policy = owns_policy
        self._last_clean: EvaluationRecord | None = None
        self._last_delivered: EvaluationRecord | None = None
        self._last_inferred_index = -1
        self._finalized = False
        self._trace_receipts: list[tuple[str, str]] = []

    @property
    def receipts(self) -> tuple[InputReceipt, ...]:
        return tuple(self._receipts)

    @property
    def forward_inputs(self) -> tuple[ForwardInput, ...]:
        return tuple(self._forward_inputs)

    def reset(self, context: PolicyEpisodeContext) -> None:
        if self._started or self._closed:
            raise RuntimeError("create a new session for each rollout")
        self._started = True
        self.policy.reset(context)

    def _open(self) -> None:
        if not self._started or self._closed or self._finalized:
            raise RuntimeError("session is not open")

    def deliver(self, clean: EvaluationRecord) -> EvaluationRecord:
        """Deliver also non-inference observations in action chunks, causally."""
        self._open()
        delivered = self.delivery.deliver(clean)
        self._last_clean, self._last_delivered = clean, delivered
        self._trace_receipts.append((canonical_hash(clean), canonical_hash(delivered)))
        return delivered

    def infer(self, clean: EvaluationRecord) -> ActionPlan:
        delivered = self.deliver(clean)
        return self.infer_delivered(delivered)

    def infer_delivered(self, delivered: EvaluationRecord) -> ActionPlan:
        """Consume the latest delivery without advancing the fault a second time."""
        self._open()
        clean = self._last_clean
        if delivered is not self._last_delivered or clean is None:
            raise ValueError("infer requires this session's latest delivered record")
        if delivered.observation.step_index <= self._last_inferred_index:
            raise ValueError("observation has already been used for inference")
        self._last_inferred_index = delivered.observation.step_index
        receipt = InputReceipt(
            clean.observation.step_index,
            canonical_hash(clean.observation),
            canonical_hash(delivered.observation),
        )
        # Append before inference so exceptions retain boundary evidence. This
        # proves call arguments, NOT encoder execution or downstream tensor use.
        self._receipts.append(receipt)
        context = QueryInputContext(
            delivered.observation.episode_id,
            len(self._receipts) - 1,
            receipt.observation_index,
            receipt.delivered_observation_sha256,
        )
        with query_input_scope(context) as events:
            try:
                return self.policy.infer(delivered.observation)
            finally:
                self._forward_inputs.extend(events)

    def commit(self, execution: PolicyExecution) -> None:
        self._open()
        self.policy.commit(execution)

    def finalize(self) -> DeliveryFinalization:
        self._open()
        final = self.delivery.finalize()
        if not isinstance(final, DeliveryFinalization) or self._trace_receipts != [
            (canonical_hash(clean), canonical_hash(delivered))
            for clean, delivered in zip(
                final.clean_records, final.delivered_records, strict=True
            )
        ]:
            raise ValueError("final trace does not match delivered observations")
        self._finalized = True
        return final

    def close(self) -> None:
        if not self._closed:
            if self._owns_policy:
                self.policy.close()
            self._closed = True

    def __enter__(self) -> InferenceSession:
        return self

    def __exit__(self, exc_type: object, exc: object, traceback: object) -> None:
        # ExitStack in the runtime must similarly own backend/server resources.
        try:
            if exc is not None and self._started:
                self.policy.abort("session_exception")
        finally:
            self.close()
