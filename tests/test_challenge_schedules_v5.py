"""Challenge schedule bounds, exact exposure, and source causality."""

from copy import deepcopy

import numpy as np
import pytest

from robotactile.kernel.optical.f4_area import (
    CHALLENGE_F4_AREA_PROFILE,
    area_dynamics,
    requested_area,
)
from robotactile.kernel.streaming.context_dynamics import (
    extend_context_parameters,
    rigid_sample,
    validate_context_schedule,
)
from robotactile.kernel.streaming.event_schedules import (
    CHALLENGE_EVENT_PROFILE,
    extend_event_parameters,
    validate_event_schedule,
)

SLOTS = ("left", "right")


def schedule(op, n=600, seed=17, start=1, period=1 / 60):
    return extend_event_parameters(
        op, seed, start, start + n,
        {"dynamic_profile": CHALLENGE_EVENT_PROFILE},
        dict(sample_period_s=period, erased_offsets=list(range(17 * n // 20)),
             lag_frames=96, skew_frames=96, hold_duration_frames=72), SLOTS,
    )


@pytest.mark.parametrize("n", [280, 300, 500, 600])
@pytest.mark.parametrize("seed", range(10))
def test_exact_quota_with_adaptive_long_bursts(n, seed):
    p = schedule("A2_frame_erasure", n, seed)
    spec = p["event_dynamics"]
    assert len(set(p["erased_offsets"])) * 20 == 17 * n
    assert set(spec["recovery_lengths"]) <= {2, 3}
    assert sum(spec["recovery_lengths"]) * 20 == 3 * n
    assert set(spec["burst_classes"]) == {"long", "ordinary"}
    for kind, length in zip(spec["burst_classes"], spec["burst_lengths"], strict=True):
        assert (24 <= length <= 36) if kind == "long" else (8 <= length <= 14)
    assert p == schedule("A2_frame_erasure", n, seed)


@pytest.mark.parametrize("n", [1, 19, 20, 21])
def test_infeasible_quota_rejected(n):
    with pytest.raises(ValueError):
        schedule("A2_frame_erasure", n)


@pytest.mark.parametrize("op", ["T1_fixed_source_delay", "T3_inter_sensor_skew"])
@pytest.mark.parametrize("seed", range(8))
def test_queue_causality_seeded_bounds_and_measured_lag(op, seed):
    p = schedule(op, seed=seed)
    sources = p["source_index_map"] if op.startswith("T1_") else p["source_index_map"]["right"]
    assert all(0 <= s <= i for i, s in enumerate(sources, 1))
    assert all(0 <= b - a <= 3 for a, b in zip(sources, sources[1:], strict=False))
    for e in p["queue_events"]:
        assert 72 <= e["accumulate_frames"] <= 108
        assert 24 <= e["dwell_frames"] <= 36
        assert 36 <= e["drain_frames"] <= 60
        assert e["peak_extra_frames"] == 72
    if op.startswith("T3_"):
        assert p["source_index_map"]["left"] == list(range(1, 601))
    assert p["event_dynamics"]["realized_mean_source_age_frames"] == sum(i - s for i, s in enumerate(sources, 1)) / 600
    short = schedule(op, n=300, seed=seed)["source_index_map"]
    assert sources[:300] == (short if op.startswith("T1_") else short["right"])
    bad = deepcopy(p)
    bad["queue_events"][0]["drain_frames"] = 35
    with pytest.raises(ValueError):
        validate_event_schedule(op, 1, 601, bad, SLOTS)


def test_seeded_queue_is_not_fixed_cycle():
    assert len({tuple(p.values()) for seed in range(8) for p in schedule("T1_fixed_source_delay", seed=seed)["queue_events"]}) > 8


def test_hold_classes_recovery_and_censor():
    p = schedule("T2_held_last_freeze")
    spec = p["event_dynamics"]
    assert spec["nominal_hold_duration_frames"] == 72
    assert set(spec["hold_classes"]) == {"short", "long"}
    for kind, (begin, end), (rbegin, rend) in zip(spec["hold_classes"], p["planned_freeze_intervals"], p["planned_recovery_intervals"], strict=True):
        assert (130 <= end - begin <= 144) if kind == "long" else (72 <= end - begin <= 86)
        assert rbegin == end and 4 <= rend - rbegin <= 12
        for i in range(rbegin, min(rend, 601)):
            assert p["source_index_map"][i - 1] == i
    assert spec["tail_policy"] == "censored_without_shortening"


def test_challenge_requires_actual_60hz():
    with pytest.raises(ValueError, match="60 Hz"):
        schedule("T1_fixed_source_delay", period=1 / 120)


def test_context_bounds_and_rest_filled_rigid_motion():
    p = extend_context_parameters("C2_frame_misregistration", 17, 1, 601,
        {"dynamic_profile": CHALLENGE_EVENT_PROFILE},
        dict(sample_period_s=1 / 60, translation_xy_px=[96, 0]))
    for e in p["context_dynamics"]["events"]:
        assert 32 <= abs(e["perpendicular_px"]) <= 44
        assert 4 <= abs(e["rotation_deg"]) <= 8
        assert .15 <= e["transition_s"] <= .30
        assert .35 - 1e-12 <= e["end_s"] - e["start_s"] - e["transition_s"] <= .80 + 1e-12
    bad = deepcopy(p)
    bad["translation_xy_px"] = [95, 0]
    with pytest.raises(ValueError):
        validate_context_schedule(1, 601, bad)
    payload = np.ones((10, 10, 3), dtype=np.uint8)
    out, missing = rigid_sample(payload, np.zeros_like(payload), (3, 0, 0))
    assert missing == pytest.approx(.3)
    assert not out[:, :3].any() and out[:, 3:].all()


def test_f4_asymmetric_dwell_and_area_cap():
    spec = area_dynamics(CHALLENGE_F4_AREA_PROFILE)
    assert spec["transition_duration_s"] == [.25, .45]
    assert spec["low_area_dwell_s"] == [.1, .2]
    assert spec["high_area_dwell_s"] == [.4, .8]
    values = [requested_area(17, "left", i / 60, profile=CHALLENGE_F4_AREA_PROFILE) for i in range(600)]
    assert min(values) == .5 and max(values) == .9
    assert values.count(.9) > values.count(.5)
