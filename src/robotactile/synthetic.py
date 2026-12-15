"""Small action-dependent CPU fixtures, not a physical simulator or real model.

Tactile/vision frames follow the development fixture. Applied actions update
proprioception; tactile means influence the toy policy's next action. This tests
the feedback and chunk delivery contract without claiming physical realism.
"""

from __future__ import annotations

from dataclasses import replace

import numpy as np

from robotactile.kernel.contracts import (
    Array,
    EvaluationRecord,
    ObservationRecord,
    build_evaluation_record,
    canonical_hash,
)
from robotactile.kernel.fixtures import make_synthetic_episode
from robotactile.model_support.closed_loop.contracts import (
    ActionPlan,
    BackendSignal,
    BackendTransition,
    ExecutionBatch,
    PolicyEpisodeContext,
    PolicyExecution,
    PolicyIdentity,
    ResetReceipt,
)


class SyntheticBackend:
    backend_id = "synthetic-feedback-v1"
    action_spec = "qpos8_next_step"
    success_predicate_id = "synthetic-no-task-success-v1"

    def __init__(self) -> None:
        self._records = make_synthetic_episode()
        self._context: PolicyEpisodeContext | None = None
        self._index = 0
        self._state = self._records[0].observation.proprio.copy()
        self.closed = False

    def reset(self, context: PolicyEpisodeContext) -> ResetReceipt:
        if self.closed or self._context is not None:
            raise RuntimeError("use a fresh synthetic backend for each episode")
        self._context = context
        return ResetReceipt(
            context.episode_id,
            context.initial_seed,
            context.exogenous_seed,
            canonical_hash(self._state),
            "synthetic-reset-v1",
            {"native_step_id": 0},
        )

    def observe(self) -> EvaluationRecord:
        if self.closed or self._context is None:
            raise RuntimeError("backend is not open")
        record = self._records[self._index]
        observation = replace(
            record.observation,
            episode_id=self._context.episode_id,
            task=self._context.task,
            seed=self._context.initial_seed,
            proprio=self._state,
        )
        return build_evaluation_record(observation, record.provenance)

    def execute(self, actions: Array) -> ExecutionBatch:
        if self.closed or self._context is None:
            raise RuntimeError("backend is not open")
        transitions = []
        for action in actions:
            if self._index == len(self._records) - 1:
                break
            self._state = self._state.copy()
            self._state[:8] = action
            self._index += 1
            signal = (
                BackendSignal.TIMEOUT
                if self._index == len(self._records) - 1
                else BackendSignal.RUNNING
            )
            transitions.append(
                BackendTransition(self.observe(), signal, self._index, {})
            )
        return ExecutionBatch(tuple(transitions), len(transitions))

    def close(self) -> None:
        self.closed = True


class StepPolicy:
    """Minimal tactile-dependent policy. Missing input remains explicit absence."""

    def __init__(self, *, horizon: int = 1) -> None:
        if type(horizon) is not int or horizon < 1:
            raise ValueError("horizon must be positive")
        self.horizon = horizon
        self.identity = PolicyIdentity(
            "synthetic-policy" if horizon == 1 else "synthetic-chunk-policy",
            canonical_hash("no-neural-checkpoint"),
            canonical_hash({"horizon": horizon}),
            "qpos8_next_step",
            True,
            True,
        )
        self.seen: list[ObservationRecord] = []
        self.commits: list[PolicyExecution] = []
        self.closed = False
        self.abort_reason: str | None = None

    def reset(self, context: PolicyEpisodeContext | None) -> None:
        self.seen.clear()
        self.commits.clear()

    def infer(self, observation: ObservationRecord) -> ActionPlan:
        self.seen.append(observation)
        action = observation.proprio[:8].astype(np.float32).copy()
        present = [
            sensor.payload for sensor in observation.tactile if sensor.payload_present
        ]
        tactile_signal = (
            sum(float(payload.mean()) / 255.0 for payload in present) / len(present)
            if present
            else 0.0
        )
        # A deliberately tiny, dimensionless toy update, not a robot controller.
        action[0] += 0.01 * tactile_signal
        return ActionPlan(
            self.identity.action_spec,
            observation.step_index,
            np.tile(action, (self.horizon, 1)),
        )

    def commit(self, execution: PolicyExecution) -> None:
        self.commits.append(execution)

    def abort(self, reason_code: str) -> None:
        self.abort_reason = reason_code

    def close(self) -> None:
        self.closed = True


class ChunkPolicy(StepPolicy):
    """Three-action plans; the engine still delivers every intervening frame."""

    def __init__(self) -> None:
        super().__init__(horizon=3)
