"""CPU-only synthetic example. Run python examples/05_pytorch_policy.py."""

import argparse
from pathlib import Path

import torch

from robotouch import TactileFault, TorchPolicy, api, evaluate_pair
from robotouch.sdk.demo import CenteringBackend, evaluate_demo

ACTION_SPEC = "qpos8_next_step"


class CenteringModel(torch.nn.Module):
    """A fixed controller with a single scalar buffer. No training required."""

    def __init__(self) -> None:
        super().__init__()
        self.register_buffer("step", torch.tensor(0.125))

    def forward(self, inputs: dict[str, torch.Tensor]) -> torch.Tensor:
        left, right = inputs["brightness"].unbind(dim=1)
        valid = inputs["present"].all(dim=1)
        target = inputs["q"].clone()
        target[:, 0] -= self.step * (left - right).sign() * valid
        return target  # [1, 8] absolute next positions


def preprocess(obs: api.ObservationRecord, device: torch.device) -> dict[str, torch.Tensor]:
    brightness, present = [], []
    for slot in ("left", "right"):
        sensor = obs.sensor(slot)
        image = sensor.payload
        valid = sensor.payload_present and image is not None
        present.append(valid)
        brightness.append(float(image.mean()) if valid else 0.0)
    return {
        "q": torch.tensor(obs.proprio, dtype=torch.float32, device=device)[None, :],
        "brightness": torch.tensor([brightness], dtype=torch.float32, device=device),
        "present": torch.tensor([present], dtype=torch.bool, device=device),
    }


def make_identity(digest: str) -> api.PolicyIdentity:
    return api.PolicyIdentity(
        system_id="demo-torch-centering",
        checkpoint_sha256=digest,
        config_sha256=api.canonical_hash({
            "model": "CenteringModel-v1",
            "features": ["left_mean_rgb", "right_mean_rgb", "present", "qpos8"],
            "missing": "hold",
            "device": "cpu",
        }),
        action_spec=ACTION_SPEC,
        consumes_tactile=True,
        supports_structural_absence=True,
    )


def make_policy(scope: api.ResourceScope, *, checkpoint: Path | None = None) -> TorchPolicy:
    """Build a fresh module for every episode, including Clean."""
    model = CenteringModel()
    if checkpoint is None:
        digest = api.canonical_hash({"step": model.step.item()})
    else:
        digest = TorchPolicy.load_state_dict(model, checkpoint)
    return TorchPolicy(
        model,
        identity=make_identity(digest),
        preprocess=preprocess,
        device="cpu",
        batched=True,
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--checkpoint", type=Path, help="Raw CenteringModel state_dict")
    parser.add_argument(
        "--all-conditions", type=Path, metavar="OUTPUT",
        help="Run Clean and all faults in the synthetic contact task and export a report.",
    )
    args = parser.parse_args()
    factory = make_policy
    if args.checkpoint is not None:
        factory = TorchPolicy.from_checkpoint(
            args.checkpoint, model_factory=CenteringModel,
            identity=make_identity, preprocess=preprocess,
        )
    if args.all_conditions is not None:
        summary = evaluate_demo(output_dir=args.all_conditions, policy_factory=factory)
        print("Synthetic coverage", summary["coverage"])
        print("Open", (args.all_conditions / "report.html").resolve())
        return
    spec = api.EpisodeSpec(
        context=api.PolicyEpisodeContext(
            episode_id="p01",
            task="demo_center",
            instruction="Balance fingertip brightness by moving the first joint.",
            initial_seed=1001,
            exogenous_seed=1001,
            action_spec=ACTION_SPEC,
        ),
        limits=api.EpisodeLimits(max_actions=6, max_queries=6),
        backend_factory=lambda scope: CenteringBackend(),
        policy_factory=factory,
        fault=TactileFault("C1", fps=60, seed=17, active_frames=6).manifest,
    )
    clean, perturbed = evaluate_pair(spec, second_episode_id="p02")
    if perturbed.failure or perturbed.cleanup_errors or not perturbed.cleanup_completed:
        raise RuntimeError(perturbed.failure, perturbed.cleanup_errors)
    for label, result in (("Clean", clean), ("C1", perturbed)):
        print(f"{label}: {result.outcome} | actions={result.action_count} "
              f"delivery_valid={result.delivery_valid}")


if __name__ == "__main__":
    main()
