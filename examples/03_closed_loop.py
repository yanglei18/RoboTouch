"""CPU toy example: compare Clean and C1 feedback on synthetic observations.

Run with python examples/03_closed_loop.py after installing RobTouch.
The fixture ends at its horizon (timeout). It has no task success metric.
"""

from robotactile.synthetic import StepPolicy, SyntheticBackend
from robtouch import api, evaluate_pair


class BalancePolicy(StepPolicy):
    """Reuse the toy policy lifecycle and make the update sensitive to slot order."""

    def __init__(self):
        super().__init__()
        self.identity = api.PolicyIdentity(
            "toy-balance",
            api.canonical_hash("no-neural-checkpoint"),
            api.canonical_hash("left-minus-right-v1"),
            SyntheticBackend.action_spec,
            consumes_tactile=True,
            supports_structural_absence=False,
        )

    def infer(self, observation: api.ObservationRecord) -> api.ActionPlan:
        left = observation.sensor("left").payload
        right = observation.sensor("right").payload
        if left is None or right is None:
            raise ValueError("This toy policy requires both tactile frames")
        # The backend writes this action into the next observation's proprio.
        action = observation.proprio[:8].copy()
        action[0] += (float(left.mean()) - float(right.mean())) / 255.0
        return api.ActionPlan(
            self.identity.action_spec, observation.step_index, action[None, :]
        )


def make_backend(scope: api.ResourceScope) -> api.SimulationBackend:
    return SyntheticBackend()


def make_policy(scope: api.ResourceScope) -> api.ClosedLoopPolicy:
    return BalancePolicy()


def main():
    context = api.PolicyEpisodeContext(
        episode_id="toy-01",
        task="balance",
        initial_seed=1001,
        exogenous_seed=1001,
        instruction="Balance the two slots",
        action_spec=SyntheticBackend.action_spec,
    )
    swap = api.FaultManifest(
        operator_id="C1_sensor_identity_misrouting",
        severity_level=5,
        operator_seed=23,
        start_index=1,
        stop_index=11,
        sensor_slots=("left", "right"),
        observability=api.Observability.BLIND,
        parameters={},
    )
    spec = api.EpisodeSpec(
        context=context,
        limits=api.EpisodeLimits(max_actions=11, max_queries=11),
        backend_factory=make_backend,
        policy_factory=make_policy,
        fault=swap,
    )
    clean, perturbed = evaluate_pair(spec, second_episode_id="toy-02")
    for label, result in (("Clean", clean), ("C1", perturbed)):
        if result.failure or result.cleanup_errors or not result.cleanup_completed:
            raise RuntimeError(label, result.failure, result.cleanup_errors)
        # C1 reverses the update during the swap. The offset persists afterward.
        positions = [
            step.delivered_observations[-1].proprio[0] for step in result.commits
        ]
        trace = " ".join(f"{x:.3f}" for x in positions)
        print(f"{label} ({result.outcome}) q[0]: {trace}")


if __name__ == "__main__":
    main()
