"""Matched, in-process policy comparison using the existing episode engine."""

from dataclasses import replace

from robotactile.api import EpisodeResult, EpisodeSpec, ResetReceipt, run_episode


def evaluate_pair(
    spec: EpisodeSpec, *, second_episode_id: str
) -> tuple[EpisodeResult, EpisodeResult]:
    """Run Clean and a fault with the same seeds and distinct opaque IDs.

    A Clean execution error prevents a second run. Inspect the second
    EpisodeResult for reset, delivery, inference and cleanup failures.
    This local helper has no worker, ledger, batch or retry side effects
    of its own. Factories remain responsible for their external resources.
    """
    if spec.fault is None:
        raise ValueError("Supply a fault manifest so the loop can open fresh state")
    if second_episode_id == spec.context.episode_id:
        raise ValueError("Supply a distinct opaque ID for the second episode")
    second_context = replace(spec.context, episode_id=second_episode_id)

    clean = run_episode(
        context=spec.context,
        limits=spec.limits,
        backend_factory=spec.backend_factory,
        policy_factory=spec.policy_factory,
        reset_validator=spec.reset_validator,
        retain_observations=spec.retain_observations,
    )
    if clean.failure or clean.cleanup_errors or not clean.cleanup_completed:
        raise RuntimeError(f"Clean failed: {clean.failure}, cleanup={clean.cleanup_errors}")
    if clean.reset is None:
        raise RuntimeError("Clean returned no reset receipt")
    initial_state = clean.reset.simulator_state_sha256

    def check_reset(receipt: ResetReceipt) -> None:
        if spec.reset_validator is not None:
            spec.reset_validator(receipt)
        if receipt.simulator_state_sha256 != initial_state:
            raise ValueError("Simulator reset differs from Clean")

    perturbed = run_episode(
        context=second_context,
        limits=spec.limits,
        backend_factory=spec.backend_factory,
        policy_factory=spec.policy_factory,
        reset_validator=check_reset,
        retain_observations=spec.retain_observations,
        fault=spec.fault,
        rest_references=spec.rest_references,
    )
    return clean, perturbed
