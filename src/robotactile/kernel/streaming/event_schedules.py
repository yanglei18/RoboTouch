"""Frozen engineering event schedules; no claim of hardware calibration."""

from __future__ import annotations

import math
import random
from typing import Any, Mapping, Sequence

LEGACY_EVENT_PROFILE = "mechanism_driven_v1"
EVENT_PROFILE = "mechanism_driven_v2"
ENHANCED_EVENT_PROFILE = "mechanism_driven_v3"
VISIBLE_EVENT_PROFILE = "mechanism_driven_v4"
CHALLENGE_EVENT_PROFILE = "mechanism_driven_v5"
SUPPORTED_EVENT_PROFILES = frozenset(
    {LEGACY_EVENT_PROFILE, EVENT_PROFILE, ENHANCED_EVENT_PROFILE, VISIBLE_EVENT_PROFILE, CHALLENGE_EVENT_PROFILE}
)
EVENT_OPERATORS = frozenset(
    {
        "A2_frame_erasure",
        "T1_fixed_source_delay",
        "T2_held_last_freeze",
        "T3_inter_sensor_skew",
    }
)


def extend_event_parameters(
    operator: str,
    seed: int,
    start: int,
    stop: int,
    supplied: Mapping[str, Any],
    base: Mapping[str, Any],
    sensor_slots: Sequence[str],
) -> dict[str, Any]:
    """Freeze the full planned schedule, independently of actual termination."""
    if supplied.get("dynamic_profile") == LEGACY_EVENT_PROFILE:
        return _extend_legacy_event_parameters(
            operator, seed, start, stop, supplied, base, sensor_slots
        )
    if (
        supplied.get("dynamic_profile")
        not in SUPPORTED_EVENT_PROFILES
        or operator not in EVENT_OPERATORS
        or (
            supplied.get("dynamic_profile") == VISIBLE_EVENT_PROFILE
            and operator.startswith("T2_")
        )
    ):
        raise ValueError("unsupported event profile/operator")
    if (
        type(supplied.get("schedule_horizon", stop)) is not int
        or supplied.get("schedule_horizon", stop) != stop
    ):
        raise ValueError("schedule_horizon must equal the frozen planned stop")
    n = stop - start
    period = float(base.get("sample_period_s", supplied.get("sample_period_s", 0.05)))
    if n <= 0 or not math.isfinite(period) or period <= 0:
        raise ValueError("positive event horizon and sample period required")
    rng = random.Random(f"{EVENT_PROFILE}:{operator}:{seed}")
    challenge = supplied["dynamic_profile"] == CHALLENGE_EVENT_PROFILE
    enhanced = supplied["dynamic_profile"] == ENHANCED_EVENT_PROFILE or challenge
    visible = supplied["dynamic_profile"] == VISIBLE_EVENT_PROFILE
    if visible:
        rng = random.Random(f"{VISIBLE_EVENT_PROFILE}:{operator}:{seed}")
    if challenge:
        if period != 1 / 60:
            raise ValueError("challenge event schedules require 60 Hz dense delivery")
        rng = random.Random(f"{CHALLENGE_EVENT_PROFILE}:{operator}:{seed}")
    result = dict(base)
    for key in ("hold_policy", "effective_hold_duration_s", "steady_state_start_index"):
        result.pop(key, None)
    spec: dict[str, Any] = dict(
        algorithm=operator.split("_")[0].lower() + "_events_v2",
        version=2,
        evidence_tier="engineering_model_uncalibrated",
        clock="dense_delivery_index",
        planned_window_frames=n,
        sample_period_s=period,
        termination_policy="execute_planned_prefix_without_resampling",
    )
    if operator.startswith("A2_"):
        count = len(base["erased_offsets"])
        clean = n - count
        runs = (
            min(count, clean, max(1, round(count / 48)))
            if clean and count
            else int(bool(count))
        )
        if enhanced and clean >= 2 and count:
            runs = min(count, max(1, round(clean / 2.5)))
        if visible or challenge:
            if 20 * count != 17 * n:
                raise ValueError(
                    "visible A2 requires an exact integer 85% erasure budget"
                )
            candidates = []
            for k in range(max(1, math.ceil(clean / 3)), clean // 2 + 1):
                if challenge:
                    for long_runs in range(1, k):
                        if 8 * k + 16 * long_runs <= count <= 14 * k + 22 * long_runs:
                            candidates.append((k, long_runs))
                    continue
                long_runs = max(1, round(k / 10))
                if 8 * k + 10 * long_runs <= count <= 14 * k + 10 * long_runs:
                    candidates.append((k, long_runs))
            if not candidates:
                raise ValueError(
                    "visible A2 budget cannot satisfy burst and fresh recovery bounds"
                )
            runs, long_runs = min(
                candidates, key=lambda pair: (abs(pair[0] - clean / 2.5), abs(pair[1] - pair[0] / 10), pair[0])
            )
            classes = ["long"] * long_runs + ["ordinary"] * (runs - long_runs)
            rng.shuffle(classes)
            lengths = [(24 if challenge else 18) if c == "long" else 8 for c in classes]
            upper = [(36 if challenge else 24) if c == "long" else 14 for c in classes]
            for _ in range(count - sum(lengths)):
                eligible = [j for j in range(runs) if lengths[j] < upper[j]]
                lengths[rng.choice(eligible)] += 1
            gaps = [2] * runs
            for j in rng.sample(range(runs), clean - 2 * runs):
                gaps[j] += 1
        else:
            lengths = [1] * runs
            # Keep legacy random draws and ordering unchanged.
            weights = [0.35 + 1.3 * (i + rng.random()) / runs for i in range(runs)]
            rng.shuffle(weights)
            for _ in range(count - runs):
                lengths[rng.choices(range(runs), weights=weights)[0]] += 1
            gaps = [1] * runs if clean else [0] * runs
            if enhanced and runs:
                gaps = [clean // runs] * runs
                for index in rng.sample(range(runs), clean % runs):
                    gaps[index] += 1
            else:
                for _ in range(clean - sum(gaps)):
                    if runs:
                        gaps[rng.randrange(runs)] += 1
        offsets: list[int] = []
        cursor = 0
        for length, gap in zip(lengths, gaps, strict=True):
            offsets.extend(range(cursor, cursor + length))
            cursor += length + gap
        result.update(erased_offsets=offsets, a2_end_policy="episode_censored_v1")
        spec.update(
            mechanism="irregular_exact_count_bursts",
            planned_erasure_count=count,
            planned_recovery_count=clean,
            burst_lengths=lengths,
            recovery_lengths=gaps,
            minimum_burst_frames=min(lengths, default=0),
            maximum_burst_frames=max(lengths, default=0),
            minimum_recovery_frames=min(gaps, default=0),
            maximum_recovery_frames=max(gaps, default=0),
        )
        if visible or challenge:
            spec.update(
                recovery_policy="fresh_current_frames_v5" if challenge else "fresh_current_frames_v4",
                burst_classes=classes,
                long_burst_range_frames=[24, 36] if challenge else [18, 24],
                ordinary_burst_range_frames=[8, 14],
                fresh_recovery_range_frames=[2, 3],
                planned_erasure_ratio=0.85,
            )
    elif operator.startswith("T2_"):
        nominal = int(base["hold_duration_frames"])
        if challenge and nominal != 72:
            raise ValueError("challenge freeze requires nominal 72 frames")
        if nominal < 1:
            raise ValueError("positive nominal hold duration required")
        result.pop("held_source_index", None)
        result.pop("hold_duration_frames", None)
        planned, intervals, anchors, recoveries, censored = [], [], [], [], []
        sources = list(range(start, stop))
        cursor = start
        first_long = rng.randrange(2) if enhanced else 0
        classes = []
        while cursor < stop:
            if enhanced:
                long = (len(planned) + first_long) % 2
                low, high = (
                    (math.ceil(1.8 * nominal), 2 * nominal)
                    if long
                    else (nominal, math.floor(1.2 * nominal))
                )
                end = cursor + rng.randint(low, high)
                classes.append("long" if long else "short")
            else:
                end = cursor + rng.randint(nominal, 2 * nominal)
            recovery = rng.randint(4, 12)
            anchor = max(0, cursor - 1)
            planned.append([cursor, end])
            intervals.append([cursor, min(end, stop)])
            anchors.append(anchor)
            recoveries.append([end, end + recovery])
            sources[cursor - start : min(end, stop) - start] = [anchor] * (
                min(end, stop) - cursor
            )
            if end + recovery > stop:
                censored.append(len(planned) - 1)
            cursor = end + recovery
        result.update(
            freeze_intervals=intervals,
            planned_freeze_intervals=planned,
            planned_recovery_intervals=recoveries,
            held_sources=anchors,
            censored_intervals=censored,
            source_index_map=sources,
        )
        spec.update(
            mechanism="held_last_then_latest",
            nominal_hold_duration_frames=nominal,
            minimum_hold_frames=nominal,
            maximum_hold_frames=2 * nominal,
            minimum_recovery_frames=4,
            maximum_recovery_frames=12,
            minimum_hold_duration_s=nominal * period,
            maximum_hold_duration_s=2 * nominal * period,
            recovery_policy="jump_to_latest_real_frame",
            tail_policy="censored_without_shortening",
        )
        if enhanced:
            spec.update(
                hold_class_policy="seeded_alternating_short_long_v3",
                hold_classes=classes,
                short_hold_range_frames=[nominal, math.floor(1.2 * nominal)],
                long_hold_range_frames=[math.ceil(1.8 * nominal), 2 * nominal],
            )
    else:
        baseline = int(
            base["lag_frames" if operator.startswith("T1_") else "skew_frames"]
        )
        maximum_extra = max(0, int(math.floor(2.0 / period)))
        if visible or challenge:
            if baseline != 96:
                raise ValueError("visible queue requires baseline delay of 96 frames")
            maximum_extra = 72
        extra: list[int] = []
        events = []
        cursor = start
        while cursor < stop:
            rise = rng.randint(
                max(1, math.ceil(2 / period)), max(1, math.floor(4 / period))
            )
            dwell = rng.randint(
                max(1, math.ceil(0.5 / period)), max(1, math.floor(1.5 / period))
            )
            drain = rng.randint(
                max(1, math.ceil(2 / period)), max(1, math.floor(4 / period))
            )
            peak = (
                rng.randint(max(1, maximum_extra // 3), maximum_extra)
                if maximum_extra
                else 0
            )
            if visible:
                rise, dwell, drain, peak = 96, 24, 48, 72
            if challenge:
                rise, dwell, drain, peak = rng.randint(72, 108), rng.randint(24, 36), rng.randint(36, 60), 72
            events.append(
                dict(
                    start=cursor,
                    accumulate_frames=rise,
                    dwell_frames=dwell,
                    drain_frames=drain,
                    peak_extra_frames=peak,
                )
            )
            cycle = [peak * j // rise for j in range(1, rise + 1)] + [peak] * dwell
            cycle += [peak - math.ceil(peak * j / drain) for j in range(1, drain + 1)]
            extra.extend(cycle[: stop - cursor])
            cursor += len(cycle)
        delays = [baseline + value for value in extra]
        sources = [
            max(0, i - d) for i, d in zip(range(start, stop), delays, strict=True)
        ]
        result.update(
            extra_delay_frames_schedule=extra,
            queue_events=events,
            warmup_censored_offsets=[
                j
                for j, (i, d) in enumerate(zip(range(start, stop), delays, strict=True))
                if i < d
            ],
            startup_policy="hold_first",
        )
        if operator.startswith("T1_"):
            result.update(lag_frames_schedule=delays, source_index_map=sources)
        else:
            result.update(
                delayed_slot=sensor_slots[-1],
                skew_frames_schedule=delays,
                source_index_map={
                    s: sources if s == sensor_slots[-1] else list(range(start, stop))
                    for s in sensor_slots
                },
            )
        spec.update(
            mechanism="dynamic_queue",
            baseline_delay_frames=baseline,
            minimum_delay_frames=baseline,
            maximum_delay_frames=baseline + maximum_extra,
            maximum_extra_delay_frames=maximum_extra,
            maximum_extra_delay_s=2.0,
            accumulate_duration_s=[2.0, 4.0],
            dwell_duration_s=[0.5, 1.5],
            drain_duration_s=[2.0, 4.0],
            drain_policy="discard_backlog_to_latest_baseline_eligible_source",
            source_order="nondecreasing_no_future_frames",
            warmup_policy="hold_first_censored",
        )
        if visible:
            spec.update(
                maximum_extra_delay_s=72 * period,
                accumulate_duration_s=[96 * period, 96 * period],
                dwell_duration_s=[24 * period, 24 * period],
                drain_duration_s=[48 * period, 48 * period],
                accumulate_frames=96,
                dwell_frames=24,
                drain_frames=48,
            )
        if challenge:
            spec.update(
                maximum_extra_delay_s=72 * period,
                accumulate_duration_s=[72 * period, 108 * period],
                dwell_duration_s=[24 * period, 36 * period],
                drain_duration_s=[36 * period, 60 * period],
                accumulate_range_frames=[72, 108],
                dwell_range_frames=[24, 36],
                drain_range_frames=[36, 60],
                maximum_source_advance_frames=3,
                planned_mean_delay_frames=sum(delays) / n,
                realized_mean_source_age_frames=sum(i - s for i, s in zip(range(start, stop), sources, strict=True)) / n,
                dose_comparison="mean_lag_must_be_measured_not_assumed_equal",
            )
    if enhanced:
        spec.update(version=3, algorithm=operator.split("_")[0].lower() + "_events_v3")
        if operator.startswith("A2_") and not challenge:
            spec.update(recovery_policy="concentrated_fresh_recovery_v3")
    if visible:
        spec.update(version=4, algorithm=operator.split("_")[0].lower() + "_events_v4")
    if challenge:
        spec.update(version=5, algorithm=operator.split("_")[0].lower() + "_events_v5")
    result.update(
        dynamic_profile=supplied["dynamic_profile"],
        event_dynamics=spec,
        schedule_horizon=stop,
    )
    validate_event_schedule(operator, start, stop, result, sensor_slots)
    return result


def validate_event_schedule(
    operator: str, start: int, stop: int, p: Mapping[str, Any], slots: Sequence[str]
) -> None:
    """Check declarations and realized schedules without invoking the compiler."""
    from robotactile.kernel.sampling import sampling_factor
    rate = sampling_factor(p)
    if p.get("dynamic_profile") == LEGACY_EVENT_PROFILE:
        _validate_legacy_event_schedule(operator, start, stop, p, slots)
        return
    spec = p["event_dynamics"]
    challenge = p.get("dynamic_profile") == CHALLENGE_EVENT_PROFILE
    enhanced = p.get("dynamic_profile") == ENHANCED_EVENT_PROFILE or challenge
    visible = p.get("dynamic_profile") == VISIBLE_EVENT_PROFILE
    version = 5 if challenge else 4 if visible else 3 if enhanced else 2
    n = stop - start
    if (
        p.get("dynamic_profile")
        not in SUPPORTED_EVENT_PROFILES
        or operator not in EVENT_OPERATORS
        or (visible and operator.startswith("T2_"))
        or spec["version"] != version
        or spec["algorithm"] != operator.split("_")[0].lower() + f"_events_v{version}"
        or spec["clock"] != "dense_delivery_index"
        or spec["evidence_tier"] != "engineering_model_uncalibrated"
        or p["schedule_horizon"] != stop
        or spec["planned_window_frames"] != n
        or n <= 0
    ):
        raise ValueError("unsupported event mechanism/horizon contract")
    period = spec["sample_period_s"]
    if (
        not isinstance(period, (int, float))
        or not math.isfinite(period)
        or period <= 0
        or (challenge and period != 1 / (60 * rate))
        or period != p.get("sample_period_s", period)
        or spec["termination_policy"] != "execute_planned_prefix_without_resampling"
    ):
        raise ValueError("invalid event clock or termination policy")
    if operator.startswith("A2_"):
        if spec["mechanism"] != "irregular_exact_count_bursts":
            raise ValueError("invalid erasure mechanism")
        offsets = list(p["erased_offsets"])
        lengths, gaps = list(spec["burst_lengths"]), list(spec["recovery_lengths"])
        if visible or challenge:
            classes = list(spec["burst_classes"])
            if (
                20 * len(offsets) != 17 * n
                or spec["planned_erasure_ratio"] != 0.85
                or spec["recovery_policy"] != ("fresh_current_frames_v5" if challenge else "fresh_current_frames_v4")
                or list(spec["long_burst_range_frames"]) != [v * rate for v in ([24, 36] if challenge else [18, 24])]
                or list(spec["ordinary_burst_range_frames"]) != [8 * rate, 14 * rate]
                or list(spec["fresh_recovery_range_frames"]) != [2 * rate, 3 * rate]
                or len(classes) != len(lengths)
                or (not challenge and classes.count("long") != max(1, round(len(classes) / 10)))
                or (challenge and not 0 < classes.count("long") < len(classes))
                or any(c not in {"long", "ordinary"} for c in classes)
                or any(
                    not (((24 * rate <= length <= 36 * rate) if challenge else (18 * rate <= length <= 24 * rate)) if c == "long" else (8 * rate <= length <= 14 * rate))
                    for c, length in zip(classes, lengths, strict=True)
                )
                or any(gap not in (2 * rate, 3 * rate) for gap in gaps)
            ):
                raise ValueError(
                    "invalid visible exact-count burst/recovery declaration"
                )
        if enhanced and not challenge:
            clean = spec["planned_recovery_count"]
            if spec.get("recovery_policy") != "concentrated_fresh_recovery_v3" or (
                clean >= 2
                and spec["planned_erasure_count"] >= math.ceil(clean / 2)
                and any(gap not in (2, 3) for gap in gaps)
            ):
                raise ValueError("invalid concentrated fresh recovery")
        expected, cursor = [], 0
        if len(lengths) != len(gaps) or any(
            type(v) is not int or v < 1 for v in lengths
        ):
            raise ValueError("invalid burst declarations")
        for length, gap in zip(lengths, gaps, strict=True):
            if (
                type(gap) is not int
                or gap < 0
                or (spec["planned_recovery_count"] and gap < 1)
            ):
                raise ValueError("invalid recovery declarations")
            expected.extend(range(cursor, cursor + length))
            cursor += length + gap
        if (
            offsets != expected
            or len(offsets) != spec["planned_erasure_count"]
            or n - len(offsets) != spec["planned_recovery_count"]
            or (lengths and cursor != n)
            or spec["minimum_burst_frames"] != min(lengths, default=0)
            or spec["maximum_burst_frames"] != max(lengths, default=0)
            or spec["minimum_recovery_frames"] != min(gaps, default=0)
            or spec["maximum_recovery_frames"] != max(gaps, default=0)
        ):
            raise ValueError("exact-count burst realization/declaration mismatch")
        return
    maps = (
        [p["source_index_map"][slot] for slot in slots]
        if operator.startswith("T3_")
        else [p["source_index_map"]]
    )
    for sources in maps:
        if len(sources) != n or any(type(s) is not int for s in sources):
            raise ValueError("invalid source schedule length/type")
        if any(
            not 0 <= s <= i for i, s in zip(range(start, stop), sources, strict=True)
        ) or any(a > b for a, b in zip(sources, sources[1:], strict=False)):
            raise ValueError("event sources must be causal and nondecreasing")
    if operator.startswith("T2_"):
        nominal = spec["nominal_hold_duration_frames"]
        if (
            type(nominal) is not int
            or nominal < 1
            or (challenge and nominal != 72 * rate)
            or spec["mechanism"] != "held_last_then_latest"
            or spec["minimum_hold_duration_s"] != nominal * period
            or spec["maximum_hold_duration_s"] != 2 * nominal * period
            or spec["recovery_policy"] != "jump_to_latest_real_frame"
            or spec["tail_policy"] != "censored_without_shortening"
            or spec["minimum_hold_frames"] != nominal
            or spec["maximum_hold_frames"] != 2 * nominal
            or spec["minimum_recovery_frames"] != 4 * rate
            or spec["maximum_recovery_frames"] != 12 * rate
        ):
            raise ValueError("invalid held-last duration contract")
        planned, intervals, anchors, recovery = (
            p["planned_freeze_intervals"],
            p["freeze_intervals"],
            p["held_sources"],
            p["planned_recovery_intervals"],
        )
        if (
            not (len(planned) == len(intervals) == len(anchors) == len(recovery))
            or not planned
        ):
            raise ValueError("freeze event declaration count mismatch")
        expected, cursor, censored = list(range(start, stop)), start, []
        if enhanced:
            classes = spec.get("hold_classes", [])
            if (
                spec.get("hold_class_policy") != "seeded_alternating_short_long_v3"
                or len(classes) != len(planned)
                or list(spec.get("short_hold_range_frames", []))
                != [nominal, rate * math.floor(1.2 * nominal / rate)]
                or list(spec.get("long_hold_range_frames", []))
                != [rate * math.ceil(1.8 * nominal / rate), 2 * nominal]
                or any(a == b for a, b in zip(classes, classes[1:], strict=False))
            ):
                raise ValueError("invalid alternating hold classes")
        for j, ((begin, end), actual, anchor, (rbegin, rend)) in enumerate(
            zip(planned, intervals, anchors, recovery, strict=True)
        ):
            if enhanced:
                kind = classes[j]
                if kind not in {"short", "long"}:
                    raise ValueError("invalid hold class")
                low, high = spec[kind + "_hold_range_frames"]
                if not low <= end - begin <= high:
                    raise ValueError("hold duration outside declared class")
            if (
                begin != cursor
                or begin >= stop
                or not nominal <= end - begin <= 2 * nominal
                or list(actual) != [begin, min(end, stop)]
                or anchor != max(0, begin - 1)
                or rbegin != end
                or not 4 * rate <= rend - rbegin <= 12 * rate
            ):
                raise ValueError("invalid held-last event/recovery")
            expected[begin - start : min(end, stop) - start] = [anchor] * (
                min(end, stop) - begin
            )
            if rend > stop:
                censored.append(j)
            cursor = rend
        if (
            cursor < stop
            or list(p["censored_intervals"]) != censored
            or list(maps[0]) != expected
        ):
            raise ValueError("freeze prefix/censor/source mismatch")
        return
    baseline = p["lag_frames" if operator.startswith("T1_") else "skew_frames"]
    period = spec["sample_period_s"]
    max_extra = 72 * rate if visible or challenge else math.floor(2 / period)
    if (
        type(baseline) is not int
        or baseline < 0
        or spec["mechanism"] != "dynamic_queue"
        or ((visible or challenge) and baseline != 96 * rate)
        or spec["maximum_extra_delay_s"] != (72 * rate * period if visible or challenge else 2.0)
        or list(spec["accumulate_duration_s"])
        != ([72 * rate * period, 108 * rate * period] if challenge else [96 * rate * period] * 2 if visible else [2.0, 4.0])
        or list(spec["dwell_duration_s"])
        != ([24 * rate * period, 36 * rate * period] if challenge else [24 * rate * period] * 2 if visible else [0.5, 1.5])
        or list(spec["drain_duration_s"])
        != ([36 * rate * period, 60 * rate * period] if challenge else [48 * rate * period] * 2 if visible else [2.0, 4.0])
        or (
            visible
            and any(
                spec[k] != v
                for k, v in (
                    ("accumulate_frames", 96 * rate),
                    ("dwell_frames", 24 * rate),
                    ("drain_frames", 48 * rate),
                )
            )
        )
        or spec["drain_policy"] != "discard_backlog_to_latest_baseline_eligible_source"
        or spec["source_order"] != "nondecreasing_no_future_frames"
        or spec["warmup_policy"] != "hold_first_censored"
        or p["startup_policy"] != "hold_first"
        or spec["baseline_delay_frames"] != baseline
        or spec["minimum_delay_frames"] != baseline
        or spec["maximum_delay_frames"] != baseline + max_extra
        or spec["maximum_extra_delay_frames"] != max_extra
    ):
        raise ValueError("baseline/maximum queue delay mismatch")
    extra, cursor = [], start
    for event in p["queue_events"]:
        rise, dwell, drain, peak = (
            event[k]
            for k in (
                "accumulate_frames",
                "dwell_frames",
                "drain_frames",
                "peak_extra_frames",
            )
        )
        if (
            event["start"] != cursor
            or cursor >= stop
            or any(type(v) is not int for v in (rise, dwell, drain, peak))
            or not (
                72 * rate <= rise <= 108 * rate if challenge else (rise == 96 * rate) if visible
                else math.ceil(2 / period) <= rise <= math.floor(4 / period)
            )
            or not (
                24 * rate <= dwell <= 36 * rate if challenge else (dwell == 24 * rate) if visible
                else math.ceil(0.5 / period) <= dwell <= math.floor(1.5 / period)
            )
            or not (
                36 * rate <= drain <= 60 * rate if challenge else (drain == 48 * rate) if visible
                else math.ceil(2 / period) <= drain <= math.floor(4 / period)
            )
            or not 0 <= peak <= max_extra
            or ((visible or challenge) and peak != 72 * rate)
        ):
            raise ValueError("queue phase duration or amplitude violation")
        for j in range(rise + dwell + drain):
            value = (
                peak * (j + 1) // rise
                if j < rise
                else peak
                if j < rise + dwell
                else peak - math.ceil(peak * (j - rise - dwell + 1) / drain)
            )
            if len(extra) < n:
                extra.append(value)
        cursor += rise + dwell + drain
    delays = p[
        "lag_frames_schedule" if operator.startswith("T1_") else "skew_frames_schedule"
    ]
    if (
        cursor < stop
        or list(p["extra_delay_frames_schedule"]) != extra
        or list(delays) != [baseline + e for e in extra]
    ):
        raise ValueError("declared queue and delay realization disagree")
    expected = [max(0, i - d) for i, d in zip(range(start, stop), delays, strict=True)]
    if challenge and (
        list(spec["accumulate_range_frames"]) != [72 * rate, 108 * rate]
        or list(spec["dwell_range_frames"]) != [24 * rate, 36 * rate]
        or list(spec["drain_range_frames"]) != [36 * rate, 60 * rate]
        or spec["maximum_source_advance_frames"] != 3
        or any(b - a > 3 for a, b in zip(expected, expected[1:], strict=False))
        or spec["planned_mean_delay_frames"] != sum(delays) / n
        or spec["realized_mean_source_age_frames"] != sum(i - s for i, s in zip(range(start, stop), expected, strict=True)) / n
        or spec["dose_comparison"] != "mean_lag_must_be_measured_not_assumed_equal"
    ):
        raise ValueError("invalid challenge queue bounds or measured lag")
    censored = [
        j
        for j, (i, d) in enumerate(zip(range(start, stop), delays, strict=True))
        if i < d
    ]
    if list(p["warmup_censored_offsets"]) != censored:
        raise ValueError("queue warmup censor declaration mismatch")
    if operator.startswith("T1_"):
        if list(maps[0]) != expected:
            raise ValueError("queue/source disagreement")
    else:
        if len(slots) != 2 or p["delayed_slot"] != slots[-1]:
            raise ValueError("skew requires fixed delayed side")
        for slot in slots:
            if list(p["source_index_map"][slot]) != (
                expected if slot == slots[-1] else list(range(start, stop))
            ):
                raise ValueError("relative skew/source disagreement")


def _extend_legacy_event_parameters(
    operator: str,
    seed: int,
    start: int,
    stop: int,
    supplied: Mapping[str, Any],
    base: Mapping[str, Any],
    sensor_slots: Sequence[str],
) -> dict[str, Any]:
    """Compile a planned horizon once; observed termination never resamples it."""
    if (
        supplied.get("dynamic_profile") != LEGACY_EVENT_PROFILE
        or operator not in EVENT_OPERATORS
    ):
        raise ValueError("unsupported event profile/operator")
    horizon = supplied.get("schedule_horizon", stop)
    if type(horizon) is not int or horizon != stop:
        raise ValueError("schedule_horizon must equal the frozen planned stop")
    n = stop - start
    if n <= 0:
        raise ValueError("event horizon must be positive")
    rng = random.Random(f"{LEGACY_EVENT_PROFILE}:{operator}:{seed}")
    result = dict(base)
    # Static one-shot descriptors must not contradict the event realization.
    for key in ("hold_policy", "effective_hold_duration_s", "steady_state_start_index"):
        result.pop(key, None)
    spec: dict[str, Any] = dict(
        algorithm=operator.split("_")[0].lower() + "_events_v1",
        version=1,
        evidence_tier="engineering_model_uncalibrated",
        clock="dense_delivery_index",
        planned_window_frames=n,
    )
    if operator.startswith("A2_"):
        count = len(base["erased_offsets"])
        clean = n - count
        # Reserve a final recovery whenever feasible, then distribute exact
        # losses among bounded runs. The feasible bound grows at high loss.
        runs = min(count, clean, max(1, (count + 3) // 4)) if clean else 1
        lengths = [count // runs + (i < count % runs) for i in range(runs)]
        rng.shuffle(lengths)
        gaps = [1] * runs if clean else [0]
        for _ in range(clean - sum(gaps)):
            gaps[rng.randrange(runs)] += 1
        offsets: list[int] = []
        cursor = 0
        for length, gap in zip(lengths, gaps, strict=True):
            offsets.extend(range(cursor, cursor + length))
            cursor += length + gap
        result.update(erased_offsets=offsets, a2_end_policy="episode_censored_v1")
        spec.update(
            planned_erasure_count=count,
            maximum_burst_frames=max(lengths),
            minimum_recovery_frames=min(gaps),
            maximum_recovery_frames=max(gaps),
        )
    elif operator.startswith("T2_"):
        nominal_hold = int(base["hold_duration_frames"])
        result.pop("held_source_index", None)
        result.pop("hold_duration_frames", None)
        limit = max(1, min(int(base["hold_duration_frames"]), max(1, n // 3)))
        intervals, anchors = [], []
        sources = list(range(start, stop))
        cursor = start
        while cursor < stop - 1:
            length = min(rng.randint(max(1, limit // 2), limit), stop - cursor - 1)
            end = cursor + length
            anchor = max(0, cursor - 1)
            intervals.append([cursor, end])
            anchors.append(anchor)
            sources[cursor - start : end - start] = [anchor] * length
            cursor = end + rng.randint(1, max(1, limit // 2))
        result.update(
            freeze_intervals=intervals, held_sources=anchors, source_index_map=sources
        )
        spec.update(
            nominal_hold_duration_frames=nominal_hold,
            maximum_hold_frames=limit,
            minimum_recovery_frames=1,
        )
    else:
        nominal = int(
            base["lag_frames" if operator.startswith("T1_") else "skew_frames"]
        )
        maximum = max(1, nominal)
        delays: list[int] = []
        delay = 0
        # Queue accumulates by at most one frame per delivery; draining by one
        # advances the source by two. Both preserve causal source ordering.
        while len(delays) < n:
            target = rng.randint(max(1, maximum // 2), maximum)
            for destination in (target, 0):
                while delay != destination and len(delays) < n:
                    delay += 1 if destination > delay else -1
                    delays.append(delay)
                dwell = rng.randint(1, max(1, maximum // 4))
                delays.extend([delay] * min(dwell, n - len(delays)))
        sources = [
            max(0, i - lag) for i, lag in zip(range(start, stop), delays, strict=True)
        ]
        if operator.startswith("T1_"):
            result.update(lag_frames_schedule=delays, source_index_map=sources)
        else:
            delayed = sensor_slots[-1]
            result.update(
                delayed_slot=delayed,
                skew_frames_schedule=delays,
                source_index_map={
                    slot: sources if slot == delayed else list(range(start, stop))
                    for slot in sensor_slots
                },
            )
        spec.update(
            minimum_delay_frames=0,
            maximum_delay_frames=maximum,
            maximum_delay_change_per_frame=1,
            source_order="nondecreasing_no_future_frames",
        )
    result.update(
        dynamic_profile=LEGACY_EVENT_PROFILE,
        event_dynamics=spec,
        schedule_horizon=horizon,
    )
    validate_event_schedule(operator, start, stop, result, sensor_slots)
    return result


def _validate_legacy_event_schedule(
    operator: str, start: int, stop: int, p: Mapping[str, Any], slots: Sequence[str]
) -> None:
    """Independent structural/mechanism predicates, without recompilation."""
    n = stop - start
    spec = p["event_dynamics"]
    if (
        spec["algorithm"] != operator.split("_")[0].lower() + "_events_v1"
        or spec["version"] != 1
        or spec["clock"] != "dense_delivery_index"
        or spec["evidence_tier"] != "engineering_model_uncalibrated"
    ):
        raise ValueError("unsupported event mechanism contract")
    if p["schedule_horizon"] != stop or spec["planned_window_frames"] != n:
        raise ValueError("event planned horizon mismatch")
    if operator.startswith("A2_"):
        offsets = list(p["erased_offsets"])
        if (
            len(offsets) != spec["planned_erasure_count"]
            or offsets != sorted(set(offsets))
            or any(type(i) is not int or not 0 <= i < n for i in offsets)
        ):
            raise ValueError("invalid exact-count erasure schedule")
        longest = run = gap = 0
        observed_gaps = []
        erased = set(offsets)
        for i in range(n):
            if i in erased:
                if gap:
                    observed_gaps.append(gap)
                gap = 0
            else:
                gap += 1
            run = run + 1 if i in erased else 0
            longest = max(longest, run)
        if gap:
            observed_gaps.append(gap)
        if any(
            not spec["minimum_recovery_frames"]
            <= gap
            <= spec["maximum_recovery_frames"]
            for gap in observed_gaps
        ):
            raise ValueError("erasure recovery exceeds declared bounds")
        if longest > spec["maximum_burst_frames"]:
            raise ValueError("erasure burst exceeds declared bound")
        if len(offsets) < n and offsets and offsets[-1] == n - 1:
            raise ValueError("planned A2 recovery missing")
        return
    maps = p["source_index_map"]
    maps = [maps[slot] for slot in slots] if operator.startswith("T3_") else [maps]
    for sources in maps:
        if len(sources) != n or any(type(s) is not int for s in sources):
            raise ValueError("invalid source schedule length/type")
        previous = -1
        for i, source in zip(range(start, stop), sources, strict=True):
            if not 0 <= source <= i or source < previous:
                raise ValueError("event sources must be causal and nondecreasing")
            previous = source
    if operator.startswith("T2_"):
        expected = list(range(start, stop))
        previous_end = start - 1
        intervals, anchors = p["freeze_intervals"], p["held_sources"]
        if len(intervals) != len(anchors):
            raise ValueError("freeze anchor count mismatch")
        for (begin, end), anchor in zip(intervals, anchors, strict=True):
            if not (
                start <= begin < end < stop
                and begin > previous_end
                and end - begin <= spec["maximum_hold_frames"]
                and anchor == max(0, begin - 1)
            ):
                raise ValueError("invalid freeze/recovery event")
            expected[begin - start : end - start] = [anchor] * (end - begin)
            previous_end = end
        if list(maps[0]) != expected:
            raise ValueError("freeze map does not hold its event anchor")
    else:
        delays = p[
            "lag_frames_schedule"
            if operator.startswith("T1_")
            else "skew_frames_schedule"
        ]
        if len(delays) != n:
            raise ValueError("delay schedule length mismatch")
        previous = 0
        for delay in delays:
            if (
                type(delay) is not int
                or not 0 <= delay <= spec["maximum_delay_frames"]
                or abs(delay - previous) > 1
            ):
                raise ValueError("queue/skew rate or bound violation")
            previous = delay
        expected = [
            max(0, i - d) for i, d in zip(range(start, stop), delays, strict=True)
        ]
        if operator.startswith("T1_"):
            if list(maps[0]) != expected:
                raise ValueError("delay/source disagreement")
        else:
            if len(slots) != 2 or p["delayed_slot"] != slots[-1]:
                raise ValueError("skew requires its fixed delayed side")
            for slot in slots:
                target = (
                    expected if slot == p["delayed_slot"] else list(range(start, stop))
                )
                if list(p["source_index_map"][slot]) != target:
                    raise ValueError("relative skew/source disagreement")
