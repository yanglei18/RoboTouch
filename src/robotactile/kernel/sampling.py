"""Explicit 60 -> 120 Hz resampling of frozen physical noise schedules.

Seeds and physical event draws come from the original compiler. Only their
sampling grid changes; task budgets and fault onset are not changed here.
"""

from __future__ import annotations

import math
from copy import deepcopy

PHYSICAL_120HZ = "physical_60_to_120hz_v1"


def sampling_factor(parameters) -> int:
    transform = parameters.get("sampling_transform")
    if transform is None:
        return 1
    if transform != PHYSICAL_120HZ or parameters.get("sample_period_s") != 1 / 120:
        raise ValueError("unsupported physical sampling transform")
    return 2


def resample_parameters(operator, start, stop, original, slots):
    """Resample the original event draws, never draw a different schedule."""
    p = deepcopy(original)
    p.pop("instance_descriptor_sha256", None)
    p.update(sampling_transform=PHYSICAL_120HZ, sample_period_s=1 / 120)
    index = lambda i: start + 2 * (i - start)
    for key in ("lag_frames", "skew_frames", "requested_source_delay_frames",
                "hold_duration_frames", "rise_duration_frames"):
        if key in p:
            p[key] *= 2
    if "schedule_horizon" in p:
        p["schedule_horizon"] = stop
    if "steady_state_start_index" in p:
        p["steady_state_start_index"] = index(p["steady_state_start_index"])
    for key in ("affected_offsets", "erased_offsets"):
        if key in p:
            p[key] = [2 * i + j for i in p[key] for j in (0, 1)]
    if "memory_beta" in p:
        p["memory_beta"] = math.exp(-p["sample_period_s"] / p["recovery_tau_s"])
    if "motion_history_max_frames" in p.get("dynamics", {}):
        p["dynamics"]["motion_history_max_frames"] *= 2
    spec = p.get("event_dynamics")
    if spec is None:
        return p
    spec["sample_period_s"] = p["sample_period_s"]
    # These fields are counts/durations, not velocities or dimensionless doses.
    for key in tuple(spec):
        if (key.endswith("_frames") and key != "maximum_source_advance_frames") or key in {
            "planned_erasure_count", "planned_recovery_count", "burst_lengths", "recovery_lengths"
        }:
            value = spec[key]
            spec[key] = [2 * x for x in value] if isinstance(value, list) else 2 * value
    if operator.startswith("A2_"):
        return p
    if operator.startswith("T2_"):
        for key in ("freeze_intervals", "planned_freeze_intervals", "planned_recovery_intervals"):
            p[key] = [[index(a), index(b)] for a, b in p[key]]
        p["held_sources"] = [max(0, a - 1) for a, _ in p["planned_freeze_intervals"]]
        sources = list(range(start, stop))
        for (a, b), anchor in zip(p["freeze_intervals"], p["held_sources"], strict=True):
            sources[a - start:b - start] = [anchor] * (b - a)
        p["source_index_map"] = sources
        return p
    extra = []
    for event in p["queue_events"]:
        event["start"] = index(event["start"])
        for key in ("accumulate_frames", "dwell_frames", "drain_frames", "peak_extra_frames"):
            event[key] *= 2
        rise, dwell, drain, peak = (event[k] for k in (
            "accumulate_frames", "dwell_frames", "drain_frames", "peak_extra_frames"))
        extra.extend([peak * j // rise for j in range(1, rise + 1)])
        extra.extend([peak] * dwell)
        extra.extend([peak - math.ceil(peak * j / drain) for j in range(1, drain + 1)])
    extra = extra[:stop - start]
    baseline = p["lag_frames" if operator.startswith("T1_") else "skew_frames"]
    delays = [baseline + e for e in extra]
    sources = [max(0, i - d) for i, d in zip(range(start, stop), delays, strict=True)]
    p["extra_delay_frames_schedule"] = extra
    p["warmup_censored_offsets"] = [j for j, d in enumerate(delays) if start + j < d]
    if operator.startswith("T1_"):
        p.update(lag_frames_schedule=delays, source_index_map=sources)
    else:
        p.update(skew_frames_schedule=delays, source_index_map={
            slot: sources if slot == p["delayed_slot"] else list(range(start, stop)) for slot in slots})
    spec["planned_mean_delay_frames"] = sum(delays) / len(delays)
    spec["realized_mean_source_age_frames"] = sum(i - s for i, s in zip(range(start, stop), sources, strict=True)) / len(sources)
    return p
