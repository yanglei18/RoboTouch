"""Run with python examples/04_evaluate_policy.py on CPU.

Copy this file and replace make_policy() to try your own model. Replace
make_spec() for a real simulator. See docs/policy-adapter.md for both paths.
The default task, sensors and controller are synthetic teaching examples.
"""

from collections.abc import Callable
from dataclasses import dataclass

import numpy as np

from robtouch import TactileFault, api, evaluate_pair

ACTION_SPEC = "qpos8_next_step"
FPS = 60
MAX_ACTIONS = 6
STEP = 0.125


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


def predict(observation: api.ObservationRecord) -> np.ndarray:
    """Move one step away from the brighter fingertip using delivered RGB."""
    left = observation.sensor("left").payload
    right = observation.sensor("right").payload
    if left is None or right is None:
        raise ValueError("The demo requires both fingertip images")
    target = observation.proprio[:8].copy()
    target[0] -= STEP * np.sign(left.mean() - right.mean())
    return target[None, :]  # One next-position target, shape [1, 8].


def make_policy(scope: api.ResourceScope) -> PolicyAdapter:
    """Replace this factory for a checkpoint, history buffer or remote session."""
    return PolicyAdapter(
        identity=api.PolicyIdentity(
            system_id="demo-centering",
            checkpoint_sha256=api.canonical_hash("demo-no-weights"),
            config_sha256=api.canonical_hash({"rule": "brightness-sign", "step": STEP}),
            action_spec=ACTION_SPEC,
            consumes_tactile=True,
            supports_structural_absence=False,
        ),
        predict=predict,
        # This rule has no state to reset, pending actions or external resources.
        begin=lambda context: None,
        advance=lambda execution: None,
        cancel=lambda reason: None,
        release=lambda: None,
    )


def make_spec() -> api.EpisodeSpec:
    """Select the task, budget and one intervention. The engine runs Clean first."""
    return api.EpisodeSpec(
        context=api.PolicyEpisodeContext(
            episode_id="p01",
            task="demo_center",
            instruction="Balance fingertip brightness by moving the first joint.",
            initial_seed=1001,
            exogenous_seed=1001,
            action_spec=ACTION_SPEC,
        ),
        limits=api.EpisodeLimits(max_actions=MAX_ACTIONS, max_queries=MAX_ACTIONS),
        backend_factory=lambda scope: CenteringBackend(),
        policy_factory=make_policy,
        fault=TactileFault("C1", fps=FPS, seed=17, active_frames=MAX_ACTIONS).manifest,
    )


def compare(
    spec: api.EpisodeSpec, second_episode_id: str
) -> tuple[api.EpisodeResult, api.EpisodeResult]:
    """Compare one matched pair. The spec carries both factories and the fault."""
    if spec.fault is None:
        raise ValueError("Select a fault for the second episode")
    clean, perturbed = evaluate_pair(spec, second_episode_id=second_episode_id)
    if perturbed.failure or perturbed.cleanup_errors or not perturbed.cleanup_completed:
        raise RuntimeError(perturbed.failure, perturbed.cleanup_errors)
    for condition, result in (("Clean", clean), (spec.fault.operator_id, perturbed)):
        print(
            f"{condition}: {result.outcome} | queries={result.query_count} "
            f"actions={result.action_count} delivery_valid={result.delivery_valid}"
        )
        if result.backend_id == CenteringBackend.backend_id:
            positions = [q[0] for step in result.commits for q in step.executed_actions]
            print("  Executed q[0]: " + " -> ".join(f"{x:.3f}" for x in positions))
    return clean, perturbed


class CenteringBackend:
    """Toy task. Each executed position determines the next two clean images."""

    backend_id = "demo-centering-v1"
    action_spec = ACTION_SPEC
    success_predicate_id = "demo-center-within-1-over-64"

    def reset(self, context: api.PolicyEpisodeContext) -> api.ResetReceipt:
        self.context = context
        self.index = 0
        self.q = np.zeros(8, dtype=np.float32)
        self.q[0] = 0.375
        self.sensors = {
            slot: api.OpticalSensor(slot, f"{slot}_rgb", "demo", api.canonical_hash(slot))
            for slot in ("left", "right")
        }
        return api.ResetReceipt(
            context.episode_id, context.initial_seed, context.exogenous_seed,
            api.canonical_hash(self.q), "demo-reset", {"native_step_id": self.index},
        )

    def observe(self) -> api.EvaluationRecord:
        delta = round(96 * float(np.clip(self.q[0], -1, 1)))
        return api.optical_record(
            episode_id=self.context.episode_id,
            task=self.context.task,
            seed=self.context.initial_seed,
            index=self.index,
            time_s=self.index / FPS,
            tactile={
                "left": np.full((32, 32, 3), 128 + delta, dtype=np.uint8),
                "right": np.full((32, 32, 3), 128 - delta, dtype=np.uint8),
            },
            sensors=self.sensors,
            phases={slot: api.ContactPhase.SUSTAINED for slot in self.sensors},
            vision={},
            proprio=self.q,
        )

    def execute(self, actions: np.ndarray) -> api.ExecutionBatch:
        transitions = []
        for target in actions:
            self.q = target.copy()
            self.index += 1
            signal = api.BackendSignal.RUNNING
            if abs(self.q[0]) <= 1 / 64:
                signal = api.BackendSignal.SUCCESS
            elif abs(self.q[0]) >= 0.5:
                signal = api.BackendSignal.TASK_FAILURE
            transitions.append(api.BackendTransition(self.observe(), signal, self.index, {}))
            if signal is not api.BackendSignal.RUNNING:
                break  # No extra actions or observations after a terminal state.
        return api.ExecutionBatch(tuple(transitions), len(transitions))

    def close(self) -> None:
        pass  # This NumPy backend owns no external handles.


if __name__ == "__main__":
    compare(make_spec(), second_episode_id="p02")
