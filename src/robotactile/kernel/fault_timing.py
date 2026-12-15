"""Reproducible fault-onset timing for paired closed-loop episodes."""

from __future__ import annotations

from robotactile.kernel.contracts import canonical_hash

FIXED_FAULT_ONSET_MODE = "fixed_v1"
EARLY_RANDOM_ONSET_MODE = "early_random_onset_v1"
EARLY_RANDOM_ONSET_DERIVATION = "robotactile.early-random-onset.v1"
DEFAULT_EARLY_ONSET_MAX_INDEX = 8
S5_IMMEDIATE_HOLD_PROFILE = "s5_immediate_hold_v1"
S5_IMMEDIATE_AT_ONSET_PROFILE = "s5_immediate_at_onset_v1"
ZERO_ONE_ONSET_DERIVATION = "robotactile.zero-one-onset.v1"


def resolve_start_index(
    start_index: int | list[int] | tuple[int, ...],
    *,
    task: str | None = None,
    seed: int | None = None,
    stop: int,
) -> int:
    """Freeze an explicit onset; [0, 1] is a seeded choice, not a time range.

    One task/rollout seed shares its draw across conditions and retries. Hashing
    uses a separate namespace and never consumes or changes an operator seed.
    Equal-probability draws do not imply a balanced finite cohort.
    """
    if type(stop) is not int or stop < 1:
        raise ValueError("observation horizon must be a positive integer")
    if type(start_index) is int:
        if not 0 <= start_index < stop:
            raise ValueError("fault window must satisfy 0 <= start < stop")
        return start_index
    if (
        not isinstance(start_index, (list, tuple))
        or any(type(value) is not int for value in start_index)
        or tuple(start_index) != (0, 1)
    ):
        raise ValueError("start_index must be an integer or the choices [0, 1]")
    if stop < 2:
        raise ValueError("both start_index choices must precede the horizon")
    if not isinstance(task, str) or not task.strip():
        raise ValueError("random start_index requires a nonempty onset_task")
    if type(seed) is not int or seed < 0:
        raise ValueError("random start_index requires a non-negative onset_seed")
    digest = canonical_hash(
        {"namespace": ZERO_ONE_ONSET_DERIVATION, "task": task, "seed": seed}
    )
    return int(digest[:16], 16) % 2


def derive_early_random_onset(
    *, task: str, seed: int, stop: int, cap: int = DEFAULT_EARLY_ONSET_MAX_INDEX
) -> int:
    """Pick a nonzero onset in the first third, capped for short episodes."""

    if not isinstance(task, str) or not task:
        raise ValueError("task must be a nonempty string")
    if type(seed) is not int or seed < 0:
        raise ValueError("seed must be a non-negative integer")
    if type(stop) is not int or stop < 4:
        raise ValueError("episode horizon is too short for an early fault onset")
    if type(cap) is not int or cap < 1:
        raise ValueError("fault_onset_max_index must be a positive integer")
    upper = min(cap, (stop - 1) // 3)
    digest = canonical_hash(
        {"namespace": EARLY_RANDOM_ONSET_DERIVATION, "task": task, "seed": seed}
    )
    return 1 + int(digest[:16], 16) % upper
