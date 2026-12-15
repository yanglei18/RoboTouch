"""Episode factories for NumPy predictors and synchronous, single-step simulators."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import KW_ONLY, dataclass
from typing import Protocol

import numpy as np

from robotouch import api

_Predict = Callable[[api.ObservationRecord], np.ndarray]


class _Simulator(Protocol):
    @property
    def native_step_id(self) -> int: ...

    def reset(self, context: api.PolicyEpisodeContext) -> api.ResetReceipt: ...
    def observe(self) -> api.EvaluationRecord: ...
    def step(self, action: np.ndarray) -> api.BackendSignal: ...


def _optional(component: object, method: str, *args: object) -> None:
    hook = getattr(component, method, None)
    if hook is not None:
        hook(*args)


def _own_if_closable(scope: api.ResourceScope, component) -> None:
    # ResourceScope deduplicates by identity if the factory registered it early.
    if callable(getattr(component, "close", None)):
        scope.own(component)


@dataclass
class _PolicyEpisode:
    identity: api.PolicyIdentity
    predict: _Predict

    def reset(self, context: api.PolicyEpisodeContext) -> None:
        _optional(self.predict, "reset", context)

    def infer(self, observation: api.ObservationRecord) -> api.ActionPlan:
        actions = self.predict(observation)
        if isinstance(actions, np.ndarray) and actions.ndim == 1:
            actions = actions[None, :]
        return api.ActionPlan(self.identity.action_spec, observation.step_index, actions)

    def commit(self, execution: api.PolicyExecution) -> None:
        _optional(self.predict, "commit", execution)

    def abort(self, reason_code: str) -> None:
        _optional(self.predict, "abort", reason_code)

    def close(self) -> None:
        pass  # The episode scope owns the predictor.


@dataclass(frozen=True)
class Policy:
    """Build a fresh callable predictor per episode, optionally with lifecycle hooks."""

    make_predictor: Callable[[api.ResourceScope], _Predict]
    _: KW_ONLY
    identity: api.PolicyIdentity

    @classmethod
    def from_callable(cls, predict: _Predict, *, identity: api.PolicyIdentity) -> Policy:
        """Share a pure, stateless prediction function across episodes."""
        return cls(lambda scope: predict, identity=identity)

    @property
    def action_spec(self) -> str:
        return self.identity.action_spec

    def __call__(self, scope: api.ResourceScope) -> api.ClosedLoopPolicy:
        predict = self.make_predictor(scope)
        _own_if_closable(scope, predict)
        if not callable(predict):
            raise TypeError("The policy factory must return a callable predictor")
        return _PolicyEpisode(identity=self.identity, predict=predict)


@dataclass
class _Backend:
    simulator: _Simulator
    backend_id: str
    action_spec: str
    success_predicate_id: str

    def reset(self, context: api.PolicyEpisodeContext) -> api.ResetReceipt:
        return self.simulator.reset(context)

    def observe(self) -> api.EvaluationRecord:
        return self.simulator.observe()

    def execute(self, actions: np.ndarray) -> api.ExecutionBatch:
        transitions = []
        for action in actions:
            signal = self.simulator.step(action)
            transition = api.BackendTransition(
                self.observe(), signal, self.simulator.native_step_id, {}
            )
            transitions.append(transition)
            if transition.signal is not api.BackendSignal.RUNNING:
                break
        return api.ExecutionBatch(tuple(transitions), len(transitions))

    def close(self) -> None:
        pass  # The episode scope owns the simulator.


@dataclass(frozen=True)
class Environment:
    """Build a fresh simulator with one clean observation per executed action."""

    make_simulator: Callable[[api.ResourceScope], _Simulator]
    _: KW_ONLY
    backend_id: str
    action_spec: str
    success_predicate_id: str

    def __call__(self, scope: api.ResourceScope) -> api.SimulationBackend:
        simulator = self.make_simulator(scope)
        _own_if_closable(scope, simulator)
        return _Backend(
            simulator, self.backend_id, self.action_spec, self.success_predicate_id
        )
