"""A custom NumPy policy on the shared synthetic contact task."""

import argparse
from pathlib import Path

import numpy as np

from robotouch import Benchmark, Environment, Policy, api
from robotouch.sdk.demo import ContactSimulator, FPS, contact_assets

GAIN = 0.02


def predict(obs: api.ObservationRecord) -> np.ndarray:
    target = obs.proprio[:8].copy()
    left = obs.sensor("left").payload
    right = obs.sensor("right").payload
    if left is not None and right is not None:
        target[0] -= GAIN * (left.mean() - right.mean())
    return target  # Hold the current position if either image is absent.


def build_benchmark() -> Benchmark:
    rest, calibration = contact_assets()
    env = Environment(
        lambda scope: ContactSimulator(rest),
        backend_id=ContactSimulator.backend_id,
        action_spec=ContactSimulator.action_spec,
        success_predicate_id=ContactSimulator.success_predicate_id,
    )
    policy = Policy.from_callable(
        predict,
        identity=api.PolicyIdentity(
            system_id="synthetic-proportional-v1",
            checkpoint_sha256=api.canonical_hash("no-weights"),
            config_sha256=api.canonical_hash({"gain": GAIN, "absent": "hold"}),
            action_spec=env.action_spec,
            consumes_tactile=True,
            supports_structural_absence=True,
        ),
    )
    return Benchmark.custom(
        task="synthetic_balance",
        model=policy,
        env=env,
        instruction="Balance the fingertip loads and hold through release.",
        seeds=[17],
        fps=FPS,
        max_actions=10 * FPS,
        rest=rest,
        spatial_calibration=calibration,
        operator_seed=17,
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-dir", type=Path, required=True)
    args = parser.parse_args()
    results = build_benchmark().evaluate(output_dir=args.output_dir)
    print(results.summary())
    print(results.report_path)
