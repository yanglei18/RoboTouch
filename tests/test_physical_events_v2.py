"""Mechanism predicates and prefix invariance for frozen v2 events."""

from copy import deepcopy

import pytest

from robotactile.kernel.streaming.event_schedules import (
    EVENT_PROFILE,
    LEGACY_EVENT_PROFILE,
    extend_event_parameters,
    validate_event_schedule,
)

SLOTS = ("left", "right")
OPS = {
    "T1": "T1_fixed_source_delay",
    "T2": "T2_held_last_freeze",
    "T3": "T3_inter_sensor_skew",
    "A2": "A2_frame_erasure",
}


def schedule(code, *, seed=17, start=0, stop=1200, profile=EVENT_PROFILE):
    base = {
        "sample_period_s": 0.05,
        "lag_frames": 12,
        "skew_frames": 12,
        "hold_duration_frames": 48,
        "erased_offsets": list(range(round((stop - start) * 0.98))),
    }
    return extend_event_parameters(
        OPS[code], seed, start, stop, {"dynamic_profile": profile}, base, SLOTS
    )


@pytest.mark.parametrize("code", OPS)
def test_version_and_seed_variation(code):
    current, legacy = schedule(code), schedule(code, profile=LEGACY_EVENT_PROFILE)
    assert current["event_dynamics"]["version"] == 2
    assert legacy["event_dynamics"]["version"] == 1
    assert current != schedule(code, seed=18)
    assert current == schedule(code)
    validate_event_schedule(OPS[code], 0, 1200, legacy, SLOTS)


@pytest.mark.parametrize("code", ["T1", "T3"])
def test_queue_floor_causal_late_prefix_and_cold_start(code):
    p = schedule(code)
    delays = p["lag_frames_schedule" if code == "T1" else "skew_frames_schedule"]
    sources = p["source_index_map"] if code == "T1" else p["source_index_map"]["right"]
    assert min(delays) == 12
    assert max(delays) > 12
    assert max(delays) <= 52
    assert sources == sorted(sources)
    assert all(i - s >= 12 for i, s in enumerate(sources) if i >= 52)
    assert all(
        i - s == d or i in p["warmup_censored_offsets"]
        for i, (s, d) in enumerate(zip(sources, delays, strict=False))
    )
    # Horizon-independent queue cycles give an identical prefix at late entry.
    longer = schedule(code, stop=1600)
    long_map = (
        longer["source_index_map"]
        if code == "T1"
        else longer["source_index_map"]["right"]
    )
    assert sources[700:1100] == long_map[700:1100]
    assert any(
        b - a > 1 for a, b in zip(sources, sources[1:], strict=False)
    )  # Explicit backlog drops.
    if code == "T3":
        assert p["source_index_map"]["left"] == list(range(1200))


def test_hold_censored_short_window_and_real_latest_recovery():
    short = schedule("T2", stop=20)
    assert short["freeze_intervals"] == [[0, 20]]
    assert short["planned_freeze_intervals"][0][1] >= 48
    assert short["censored_intervals"] == [0]
    p = schedule("T2")
    for (begin, end), (rbegin, rend), anchor in zip(
        p["planned_freeze_intervals"],
        p["planned_recovery_intervals"],
        p["held_sources"],
        strict=False,
    ):
        assert 48 <= end - begin <= 96 and 4 <= rend - rbegin <= 12
        assert anchor == max(0, begin - 1)
        assert p["source_index_map"][begin : min(end, 1200)] == [anchor] * (
            min(end, 1200) - begin
        )
        assert p["source_index_map"][rbegin : min(rend, 1200)] == list(
            range(rbegin, min(rend, 1200))
        )


def test_a2_exact_irregular_full_window_not_repeated_blocks():
    p = schedule("A2", stop=288)
    assert len(p["erased_offsets"]) == 282
    lengths = p["event_dynamics"]["burst_lengths"]
    assert max(lengths) - min(lengths) > 10
    assert min(lengths) > 10
    longer = schedule("A2", stop=864)
    erased = set(longer["erased_offsets"])
    assert [i in erased for i in range(288)] != [i in erased for i in range(288, 576)]


@pytest.mark.parametrize("code", OPS)
def test_independent_validator_rejects_schedule_tamper(code):
    p = deepcopy(schedule(code))
    if code == "A2":
        p["erased_offsets"].pop()
    elif code == "T2":
        p["planned_freeze_intervals"][0][1] = 3
    else:
        p["extra_delay_frames_schedule"][20] += 1
    with pytest.raises(ValueError):
        validate_event_schedule(OPS[code], 0, 1200, p, SLOTS)


@pytest.mark.parametrize("profile", [LEGACY_EVENT_PROFILE, EVENT_PROFILE])
@pytest.mark.parametrize("code", ["T1", "T2", "T3"])
def test_streaming_provenance_real_sources_and_bounded_cache(code, profile):
    from test_dynamic_noise import optical_fixture

    from robotactile.kernel.manifests import FaultManifest, Observability
    from robotactile.kernel.streaming.session import StreamingFaultSession

    manifest = FaultManifest(
        OPS[code],
        5,
        17,
        0,
        160,
        SLOTS,
        Observability.BLIND,
        {
            "dynamic_profile": profile,
            "sample_period_s": 0.05,
            "temporal_schedule": "full_episode_v1",
        },
        severity_registry="optical_marker_v1",
    )
    session = StreamingFaultSession(manifest)
    clean, _ = optical_fixture(160)
    for index, record in enumerate(clean):
        delivered = session.deliver_one(record)
        for slot in SLOTS:
            source_map = manifest.parameters["source_index_map"]
            source = source_map[slot][index] if code == "T3" else source_map[index]
            assert delivered.provenance_for(slot).source_index == source
            assert (
                delivered.provenance_for(slot).payload_sha256
                == clean[source].provenance_for(slot).payload_sha256
            )
        assert session.retained_source_count <= session.maximum_source_age + 1
