"""Integration template for an existing single-step or chunk policy.

Adapt PolicyAdapter to the caller's native model. Supply a new adapter and
simulator on every factory call. See docs/policy-adapter.md for the contracts.
This file intentionally has no launcher or executable model configuration.
"""

from collections.abc import Callable
from dataclasses import dataclass

import numpy as np

from robtouch import api, evaluate_pair


@dataclass
class PolicyAdapter:
    """Bind your native callbacks to the episode engine's policy interface.

    predict owns preprocessing and receives only the delivered observation.
    It returns a finite [horizon, 8] action array in the declared action space.
    """

    identity: api.PolicyIdentity
    begin: Callable[[api.PolicyEpisodeContext], None]
    predict: Callable[[api.ObservationRecord], np.ndarray]
    advance: Callable[[api.PolicyExecution], None]
    cancel: Callable[[str], None]
    release: Callable[[], None]

    def reset(self, context: api.PolicyEpisodeContext) -> None:
        self.begin(context)

    def infer(self, observation: api.ObservationRecord) -> api.ActionPlan:
        return api.ActionPlan(
            self.identity.action_spec, observation.step_index, self.predict(observation)
        )

    def commit(self, execution: api.PolicyExecution) -> None:
        # A simulator may stop before it executes the entire predicted chunk.
        self.advance(execution)

    def abort(self, reason_code: str) -> None:
        self.cancel(reason_code)

    def close(self) -> None:
        self.release()


def compare(spec: api.EpisodeSpec, second_episode_id: str):
    """Compare one matched pair. The spec carries both factories and the fault."""
    clean, perturbed = evaluate_pair(spec, second_episode_id=second_episode_id)
    if perturbed.failure or perturbed.cleanup_errors or not perturbed.cleanup_completed:
        raise RuntimeError(perturbed.failure, perturbed.cleanup_errors)
    for condition, result in (("Clean", clean), ("Fault", perturbed)):
        print(condition, result.outcome, result.query_count, result.action_count)
    return clean, perturbed
