"""V3 bounded event contrast without changing legacy timing or totals."""

from copy import deepcopy

import numpy as np
import pytest
from test_physical_events_v2 import OPS, SLOTS, schedule

from robotactile.kernel.streaming.context_dynamics import (
    CONTEXT_PROFILE,
    ENHANCED_CONTEXT_PROFILE,
    extend_context_parameters,
    pose_at,
    validate_context_schedule,
)
from robotactile.kernel.streaming.event_schedules import (
    ENHANCED_EVENT_PROFILE,
    EVENT_PROFILE,
    validate_event_schedule,
)


@pytest.mark.parametrize("code", ["T1", "T3"])
def test_queue_v3_retains_exact_v2_source_schedule(code):
    old, new = schedule(code), schedule(code, profile=ENHANCED_EVENT_PROFILE)
    assert old["source_index_map"] == new["source_index_map"]
    assert old["queue_events"] == new["queue_events"]
    assert old["extra_delay_frames_schedule"] == new["extra_delay_frames_schedule"]
    assert EVENT_PROFILE == "mechanism_driven_v2"


@pytest.mark.parametrize("stop", [20, 50, 100, 150, 288, 864, 1200])
def test_a2_v3_exact_count_concentrates_recovery(stop):
    p = schedule("A2", stop=stop, profile=ENHANCED_EVENT_PROFILE)
    assert len(p["erased_offsets"]) == round(stop * 0.98)
    clean = stop - len(p["erased_offsets"])
    gaps = p["event_dynamics"]["recovery_lengths"]
    assert sum(gaps) == clean
    if clean >= 2:
        assert all(gap in (2, 3) for gap in gaps)
    assert p == schedule("A2", stop=stop, profile=ENHANCED_EVENT_PROFILE)
    validate_event_schedule(OPS["A2"], 0, stop, p, SLOTS)


def test_t2_v3_alternating_classes_and_fresh_recovery():
    p = schedule("T2", profile=ENHANCED_EVENT_PROFILE)
    classes = p["event_dynamics"]["hold_classes"]
    assert all(a != b for a, b in zip(classes, classes[1:], strict=False))
    for kind, (begin, end), (rbegin, rend) in zip(
        classes,
        p["planned_freeze_intervals"],
        p["planned_recovery_intervals"],
        strict=True,
    ):
        low, high = (48, 57) if kind == "short" else (87, 96)
        assert low <= end - begin <= high
        assert 4 <= rend - rbegin <= 12
        assert p["source_index_map"][rbegin : min(rend, 1200)] == list(
            range(rbegin, min(rend, 1200))
        )
    altered = deepcopy(p)
    altered["event_dynamics"]["hold_classes"][0] = "invalid"
    with pytest.raises(ValueError):
        validate_event_schedule(OPS["T2"], 0, 1200, altered, SLOTS)
    short = schedule("T2", stop=12, profile=ENHANCED_EVENT_PROFILE)
    assert short["freeze_intervals"] == [[0, 12]]
    assert short["planned_freeze_intervals"][0][1] >= 48


def test_c2_v3_envelope_timing_baseline_and_independent_validation():
    def build(profile):
        return extend_context_parameters(
            "C2_frame_misregistration",
            17,
            0,
            1200,
            {"dynamic_profile": profile},
            {"sample_period_s": 0.05, "translation_xy_px": [96, 0]},
        )

    old, new = build(CONTEXT_PROFILE), build(ENHANCED_CONTEXT_PROFILE)
    assert new["translation_xy_px"] == [96, 0]
    assert new == build(ENHANCED_CONTEXT_PROFILE)
    for a, b in zip(
        old["context_dynamics"]["events"],
        new["context_dynamics"]["events"],
        strict=True,
    ):
        assert [a[key] for key in ("start_s", "transition_s", "end_s")] == [
            b[key] for key in ("start_s", "transition_s", "end_s")
        ]
        assert 12 <= abs(b["perpendicular_px"]) <= 24
        assert 2 <= abs(b["rotation_deg"]) <= 4
    for time in np.linspace(0, 60, 300):
        slip, angle = pose_at(new["context_dynamics"], time)
        assert abs(slip) <= 24 and abs(angle) <= 4
    altered = deepcopy(new)
    altered["context_dynamics"]["events"][0]["rotation_deg"] = 5
    with pytest.raises(ValueError):
        validate_context_schedule(0, 1200, altered)
