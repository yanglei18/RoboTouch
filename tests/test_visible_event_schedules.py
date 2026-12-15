"""Exact exposure and observable causal queues for the opt-in v4 profile."""

from copy import deepcopy
from types import SimpleNamespace

import pytest

from robotactile.kernel.fixtures import make_synthetic_episode
from robotactile.kernel.manifests import Observability
from robotactile.kernel.streaming.availability_context import apply_availability
from robotactile.kernel.streaming.event_schedules import (
    VISIBLE_EVENT_PROFILE,
    extend_event_parameters,
    validate_event_schedule,
)
from robotactile.kernel.streaming.temporal import maximum_source_age

SLOTS = ("left", "right")


def compile_visible(op, n=300, seed=17, start=1, period=1 / 60):
    base = dict(
        sample_period_s=period,
        erased_offsets=list(range(17 * n // 20)),
        lag_frames=96,
        skew_frames=96,
        hold_duration_frames=48,
    )
    return extend_event_parameters(
        op,
        seed,
        start,
        start + n,
        {"dynamic_profile": VISIBLE_EVENT_PROFILE},
        base,
        SLOTS,
    )


@pytest.mark.parametrize("n", [300, 500, 600])
@pytest.mark.parametrize("seed", range(12))
def test_exact_85_percent_bounded_irregular_bursts(n, seed):
    p = compile_visible("A2_frame_erasure", n, seed)
    spec = p["event_dynamics"]
    assert len(p["erased_offsets"]) == 17 * n // 20
    assert len(set(p["erased_offsets"])) == 17 * n // 20
    assert sum(spec["recovery_lengths"]) == 3 * n // 20
    assert set(spec["recovery_lengths"]) <= {2, 3}
    assert spec["burst_classes"].count("long") == max(
        1, round(len(spec["burst_classes"]) / 10)
    )
    for c, length in zip(spec["burst_classes"], spec["burst_lengths"], strict=True):
        assert (18 <= length <= 24) if c == "long" else (8 <= length <= 14)
    assert n - 1 not in p["erased_offsets"]  # Final planned delivery is fresh.
    assert p == compile_visible("A2_frame_erasure", n, seed)
    validate_event_schedule("A2_frame_erasure", 1, n + 1, p, SLOTS)


@pytest.mark.parametrize("n", [1, 2, 19, 20, 21])
def test_infeasible_erasure_budget_is_rejected(n):
    with pytest.raises(ValueError, match="exact integer|cannot satisfy"):
        compile_visible("A2_frame_erasure", n)


def test_small_feasible_erasure_window_and_seed_diversity():
    p = compile_visible("A2_frame_erasure", 40)
    assert len(p["erased_offsets"]) == 34
    assert len(p["event_dynamics"]["burst_lengths"]) == 2
    variants = {
        tuple(compile_visible("A2_frame_erasure", 300, seed)["erased_offsets"])
        for seed in range(8)
    }
    assert len(variants) > 1


@pytest.mark.parametrize("op", ["T1_fixed_source_delay", "T3_inter_sensor_skew"])
@pytest.mark.parametrize("n", [1, 2, 40, 300, 500, 600])
@pytest.mark.parametrize("start", [0, 1, 20])
def test_queue_order_visibility_and_bounded_retention(op, n, start):
    p = compile_visible(op, n, start=start)
    maps = p["source_index_map"]
    delayed = maps if op.startswith("T1_") else maps["right"]
    assert delayed == sorted(delayed)
    assert all(
        0 <= source <= i
        for i, source in zip(range(start, start + n), delayed, strict=True)
    )
    assert all(
        96 <= age <= 168
        for age in p[
            "lag_frames_schedule" if op.startswith("T1_") else "skew_frames_schedule"
        ]
    )
    if n >= 300:
        assert len(set(delayed)) > 30
        assert delayed[-1] > 0
    if op.startswith("T3_"):
        assert maps["left"] == list(range(start, start + n))
    manifest = SimpleNamespace(
        operator_id=op,
        start_index=start,
        stop_index=start + n,
        parameters=p,
        sensor_slots=SLOTS,
    )
    assert maximum_source_age(manifest) <= 168
    validate_event_schedule(op, start, start + n, p, SLOTS)


def test_frames_independent_of_seconds_and_frozen_prefix():
    op = "T1_fixed_source_delay"
    p = compile_visible(op, 600)
    assert (
        p["source_index_map"]
        == compile_visible(op, 600, period=1 / 120)["source_index_map"]
    )
    assert p["source_index_map"][:300] == compile_visible(op, 300)["source_index_map"]
    a2 = compile_visible("A2_frame_erasure")
    frozen = deepcopy(a2)
    # Reading a truncated executed prefix never reallocates its planned budget.
    prefix = [offset for offset in a2["erased_offsets"] if offset < 73]
    assert prefix
    assert a2 == frozen
    assert (
        a2["event_dynamics"]["termination_policy"]
        == "execute_planned_prefix_without_resampling"
    )


@pytest.mark.parametrize(
    "op", ["A2_frame_erasure", "T1_fixed_source_delay", "T3_inter_sensor_skew"]
)
def test_independent_validator_rejects_tampering(op):
    p = compile_visible(op)
    if op.startswith("A2_"):
        p["event_dynamics"]["recovery_lengths"][0] = 1
    else:
        p["queue_events"][0]["peak_extra_frames"] = 71
    with pytest.raises(ValueError):
        validate_event_schedule(op, 1, 301, p, SLOTS)


def test_t2_cannot_silently_adopt_v4():
    with pytest.raises(ValueError, match="unsupported"):
        compile_visible("T2_held_last_freeze")


def test_recovery_delivers_current_fresh_record_without_source_holding():
    p = compile_visible("A2_frame_erasure", 40)
    affected = frozenset(1 + offset for offset in p["erased_offsets"])
    manifest = SimpleNamespace(
        operator_id="A2_frame_erasure",
        sensor_slots=SLOTS,
        observability=Observability.BLIND,
    )
    clean = make_synthetic_episode(41)
    for i, record in enumerate(clean):
        delivered = apply_availability(record, manifest, affected)
        if i not in affected:
            assert delivered is record
            for slot in SLOTS:
                assert delivered.provenance_for(slot).source_index == i
                assert delivered.observation.sensor(slot).payload_present
        else:
            for slot in SLOTS:
                assert not delivered.observation.sensor(slot).payload_present
                assert delivered.provenance_for(slot).source_index is None
