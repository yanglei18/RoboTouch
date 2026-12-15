"""Explicit source-clock F4 area envelope; no change to static F4 defaults."""

from __future__ import annotations

import math

from robotactile.kernel.contracts import canonical_hash

F4_AREA_PROFILE = "intermittent_boundary_50_80_v1"
VISIBLE_F4_AREA_PROFILE = "intermittent_boundary_50_90_v2"
CHALLENGE_F4_AREA_PROFILE = "intermittent_boundary_50_90_v3"


def area_dynamics(profile: str = F4_AREA_PROFILE) -> dict:
    """Canonical specification: dose is the maximum, never the mean area."""
    if profile == CHALLENGE_F4_AREA_PROFILE:
        return {
            "min_area_fraction": 0.50,
            "max_area_fraction": 0.90,
            "dose_semantics": "maximum_area_envelope",
            "clock": "source_elapsed_seconds_from_first_active_frame",
            "mechanism": "fixed_50_percent_core_intermittent_outer_40_percent",
            "transition": "cubic_smoothstep",
            "transition_duration_s": [0.25, 0.45],
            "low_area_dwell_s": [0.10, 0.20],
            "high_area_dwell_s": [0.40, 0.80],
            "duration_seed": "canonical_hash_profile_seed_slot_halfcycle_kind_v1",
        }
    if profile not in {F4_AREA_PROFILE, VISIBLE_F4_AREA_PROFILE}:
        raise ValueError("unsupported F4 area profile")
    visible = profile == VISIBLE_F4_AREA_PROFILE
    return {
        "min_area_fraction": 0.50,
        "max_area_fraction": 0.90 if visible else 0.80,
        "dose_semantics": "maximum_area_envelope",
        "clock": "source_elapsed_seconds_from_first_active_frame",
        "mechanism": "fixed_50_percent_core_intermittent_outer_40_percent" if visible
        else "fixed_50_percent_core_intermittent_outer_30_percent",
        "transition": "cubic_smoothstep",
        "transition_duration_s": [0.30, 0.55] if visible else [1.0, 1.6],
        "endpoint_dwell_s": [0.15, 0.25] if visible else [0.15, 0.35],
        "duration_seed": "canonical_hash_profile_seed_slot_halfcycle_kind_v1",
    }


def requested_area(seed: int, slot: str, elapsed_s: float, *, profile: str = F4_AREA_PROFILE) -> float:
    """Alternate endpoints with independent seeded dwell/transition durations."""
    if not math.isfinite(elapsed_s) or elapsed_s < 0:
        raise ValueError("F4 area elapsed source time must be finite and nonnegative")
    remaining = elapsed_s
    spec = area_dynamics(profile)
    maximum = spec["max_area_fraction"]
    challenge = profile == CHALLENGE_F4_AREA_PROFILE
    dwell_min = spec["low_area_dwell_s" if challenge else "endpoint_dwell_s"][0]
    transition_min = spec["transition_duration_s"][0]
    cycle = 0
    while True:
        durations = {}
        dwell_low, dwell_high = spec["low_area_dwell_s" if cycle % 2 == 0 else "high_area_dwell_s"] if challenge else (dwell_min, dwell_min + (0.10 if profile == VISIBLE_F4_AREA_PROFILE else 0.20))
        for kind, low, span in (
            ("dwell", dwell_low, dwell_high - dwell_low if challenge else 0.10 if profile == VISIBLE_F4_AREA_PROFILE else 0.20),
            ("transition", transition_min, 0.20 if challenge else 0.25 if profile == VISIBLE_F4_AREA_PROFILE else 0.60),
        ):
            digest = canonical_hash({
                "profile": profile, "seed": seed, "slot": slot,
                "halfcycle": cycle, "kind": kind,
            })
            durations[kind] = low + span * int(digest[:16], 16) / float(0xFFFFFFFFFFFFFFFF)
        start, end = (0.5, maximum) if cycle % 2 == 0 else (maximum, 0.5)
        if remaining <= durations["dwell"]:
            return start
        remaining -= durations["dwell"]
        if remaining <= durations["transition"]:
            fraction = remaining / durations["transition"]
            smooth = fraction * fraction * (3.0 - 2.0 * fraction)
            return min(maximum, max(0.5, start + (end - start) * smooth))
        remaining -= durations["transition"]
        cycle += 1
