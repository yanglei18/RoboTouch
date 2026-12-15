"""Mechanism schedules: planned exposure, causality and bounded retention."""

from copy import deepcopy
from types import SimpleNamespace

import pytest

from robotactile.kernel.fixtures import make_synthetic_episode
from robotactile.kernel.manifests import Observability
from robotactile.kernel.operator_validators import validate_operator_semantics
from robotactile.kernel.streaming.event_schedules import (
    EVENT_OPERATORS,
    extend_event_parameters,
    validate_event_schedule,
)
from robotactile.kernel.streaming.event_schedules import (
    LEGACY_EVENT_PROFILE as EVENT_PROFILE,
)
from robotactile.kernel.streaming.temporal import apply_temporal, maximum_source_age

SLOTS = ("left", "right")


def compile_event(op, length=40, start=0, dose=9):
    base = dict(
        erased_offsets=list(range(min(dose, length))),
        lag_frames=dose,
        skew_frames=dose,
        hold_duration_frames=dose,
    )
    return extend_event_parameters(
        op, 17, start, start + length, {"dynamic_profile": EVENT_PROFILE}, base, SLOTS
    )


@pytest.mark.parametrize("op", sorted(EVENT_OPERATORS))
@pytest.mark.parametrize("length", [1, 2, 3, 9, 60])
@pytest.mark.parametrize("start", [0, 5])
def test_schedule_short_high_dose_and_cache(op, length, start):
    p = compile_event(op, length, start, 100)
    validate_event_schedule(op, start, start + length, p, SLOTS)
    assert p == compile_event(op, length, start, 100)
    if op.startswith("A2"):
        assert len(p["erased_offsets"]) == length
        return
    maps = p["source_index_map"]
    maps = list(maps.values()) if isinstance(maps, dict) else [maps]
    ages = []
    for sources in maps:
        assert sources == sorted(sources)
        ages.extend(
            i - s for i, s in zip(range(start, start + length), sources, strict=False)
        )
    manifest = SimpleNamespace(
        operator_id=op,
        start_index=start,
        stop_index=start + length,
        parameters=p,
        sensor_slots=SLOTS,
    )
    assert maximum_source_age(manifest) == max(ages)


@pytest.mark.parametrize("count", [1, 2, 7, 19, 20])
def test_exact_erasure_count_and_recovery(count):
    p = compile_event("A2_frame_erasure", 20, dose=count)
    assert len(p["erased_offsets"]) == count
    if count < 20:
        assert 19 not in p["erased_offsets"]


@pytest.mark.parametrize("op", sorted(EVENT_OPERATORS))
def test_frozen_prefix_and_tamper(op):
    p = compile_event(op)
    original = deepcopy(p)
    # Reading a censored prefix must leave the planned descriptor untouched.
    for actual in [1, 7, 19]:
        if op.startswith("A2"):
            assert all(i < actual for i in p["erased_offsets"] if i < actual)
        else:
            maps = p["source_index_map"]
            sources = maps["right"] if isinstance(maps, dict) else maps
            assert len(sources[:actual]) == actual
        assert p == original
    if op.startswith("A2"):
        p["erased_offsets"][-1] = 40
    elif op.startswith("T3"):
        p["source_index_map"]["right"][3] = 999
    else:
        p["source_index_map"][3] = 999
    with pytest.raises(ValueError):
        validate_event_schedule(op, 0, 40, p, SLOTS)


@pytest.mark.parametrize("op", ["T1_fixed_source_delay", "T3_inter_sensor_skew"])
def test_queue_accumulates_and_drains(op):
    p = compile_event(op, 100, dose=5)
    lag = p["lag_frames_schedule" if op.startswith("T1") else "skew_frames_schedule"]
    assert max(lag) > 0 and 0 in lag
    assert all(abs(a - b) <= 1 for a, b in zip(lag, lag[1:], strict=False))


def test_freeze_anchor_and_recovery():
    p = compile_event("T2_held_last_freeze", 40, dose=8)
    assert len(p["freeze_intervals"]) > 1
    for (begin, end), anchor in zip(
        p["freeze_intervals"], p["held_sources"], strict=False
    ):
        assert p["source_index_map"][begin:end] == [anchor] * (end - begin)
        assert p["source_index_map"][end] == end


def test_refuse_horizon_rewrite():
    with pytest.raises(ValueError, match="planned stop"):
        extend_event_parameters(
            "T1_fixed_source_delay",
            1,
            0,
            8,
            {"dynamic_profile": EVENT_PROFILE, "schedule_horizon": 20},
            {"lag_frames": 3},
            SLOTS,
        )


@pytest.mark.parametrize("op", sorted(EVENT_OPERATORS - {"A2_frame_erasure"}))
def test_delivery_prefix_sources_timestamps_and_recovery(op):
    p = compile_event(op, 40, dose=5)
    manifest = SimpleNamespace(
        operator_id=op,
        start_index=0,
        stop_index=40,
        parameters=p,
        sensor_slots=SLOTS,
        observability=Observability.BLIND,
        active=lambda i: 0 <= i < 40,
    )
    clean = make_synthetic_episode(40)
    delivered = tuple(
        apply_temporal(record, manifest, clean.__getitem__) for record in clean
    )
    for actual in (1, 7, 40):
        codes, failures, metrics = [], [], {}
        validate_operator_semantics(
            clean[:actual], delivered[:actual], manifest, codes, failures, metrics
        )
        assert not failures
        for index, record in enumerate(delivered[:actual]):
            for slot in SLOTS:
                source = record.provenance_for(slot).source_index
                assert (
                    record.provenance_for(slot).source_time_s
                    == clean[source].provenance_for(slot).source_time_s
                )
                assert (
                    record.observation.sensor(slot).delivery_time_s
                    == clean[index].observation.sensor(slot).delivery_time_s
                )
    if op.startswith("T2"):
        for _, end in p["freeze_intervals"]:
            assert delivered[end] is clean[end]
