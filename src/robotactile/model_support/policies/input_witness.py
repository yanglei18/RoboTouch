"""Passive policy-boundary witnesses; no extra inference or model-state changes.

Delivery and observed zero-fill adaptation are separate. These are NOT server
preprocessor tensor attestations; commit is never called a network query.
"""

from __future__ import annotations

import hashlib
import time
from contextvars import ContextVar
from pathlib import Path
from typing import Any

from robotactile.kernel.contracts import ObservationRecord, array_sha256

_ADAPTED: ContextVar[dict[int, dict[str, Any]] | None] = ContextVar(
    "robotactile_adapted_input", default=None
)


SCHEMA = "robotactile_policy_input_witness_v1"


def tactile_summary(observation: ObservationRecord) -> dict[str, Any]:
    return {
        sensor.slot_id: {
            "present": sensor.payload_present,
            "sha256": array_sha256(sensor.payload),
            "shape": list(sensor.payload.shape) if sensor.payload is not None else None,
            "dtype": str(sensor.payload.dtype) if sensor.payload is not None else None,
        }
        for sensor in observation.tactile
    }


def observe_adapted_input(observation: ObservationRecord) -> None:
    """Called at the actual zero-fill return boundary, including VTLA wiring."""
    active = _ADAPTED.get()
    if active is not None:
        active[observation.step_index] = tactile_summary(observation)


class InputWitnessPolicy:
    """Transparent observer around the registered infer and commit calls."""

    def __init__(self, policy: Any) -> None:
        self._policy = policy
        self.identity = policy.identity
        self.events: list[dict[str, Any]] = []

    def reset(self, context: Any) -> None:
        self.events.clear()
        self._policy.reset(context)

    def _event(self, stage: str, observation: ObservationRecord) -> dict[str, Any]:
        return {
            "stage": stage,
            "observation_index": observation.step_index,
            "sampled_at_unix_ns": time.time_ns(),
            "delivered": tactile_summary(observation),
        }

    def infer(self, observation: ObservationRecord) -> Any:
        event = self._event("infer", observation)
        adapted: dict[int, dict[str, Any]] = {}
        token = _ADAPTED.set(adapted)
        try:
            result = self._policy.infer(observation)
            event.update(action_plan_sha256=result.sha256, call_completed=True)
            return result
        finally:
            _ADAPTED.reset(token)
            event["adapted"] = adapted.get(observation.step_index)
            self.events.append(event)

    def commit(self, execution: Any) -> None:
        adapted: dict[int, dict[str, Any]] = {}
        token = _ADAPTED.set(adapted)
        completed = False
        try:
            self._policy.commit(execution)
            completed = True
        finally:
            _ADAPTED.reset(token)
            for observation in execution.delivered_observations:
                event = self._event("commit", observation)
                event.update(
                    action_plan_sha256=execution.action_plan_sha256,
                    call_completed=completed,
                    adapted=adapted.get(observation.step_index),
                )
                self.events.append(event)

    def abort(self, reason_code: str) -> None:
        self._policy.abort(reason_code)

    def close(self) -> None:
        self._policy.close()


def witness_path(output: Path) -> Path:
    # A sibling belongs to the same attempt but leaves the strict artifact member
    # manifest untouched. It is pinned separately by the group result digest.
    return output.with_name(output.name + ".policy_input_witness.jsonl")


def witness_sha256(payload: bytes) -> str:
    return hashlib.sha256(payload).hexdigest()
