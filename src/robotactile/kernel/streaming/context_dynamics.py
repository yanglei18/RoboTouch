"""Seeded loose-mount optical surrogate, not measured camera kinematics.

Only the camera-to-membrane transform changes. Contact centroid motion is not
used as camera motion. The permanent registered translation is never cancelled.
"""

from __future__ import annotations

import math
import random
from typing import Any, Mapping

import numpy as np

CONTEXT_PROFILE = "mechanism_driven_v2"
ENHANCED_CONTEXT_PROFILE = "mechanism_driven_v3"
VISIBLE_CONTEXT_PROFILE = "mechanism_driven_v4"
CHALLENGE_CONTEXT_PROFILE = "mechanism_driven_v5"
SUPPORTED_CONTEXT_PROFILES = frozenset({CONTEXT_PROFILE, ENHANCED_CONTEXT_PROFILE, VISIBLE_CONTEXT_PROFILE, CHALLENGE_CONTEXT_PROFILE})
CONTEXT_OPERATORS = frozenset({"C2_frame_misregistration"})


def extend_context_parameters(operator, seed, start, stop, supplied, base):
    if (
        operator not in CONTEXT_OPERATORS
        or supplied.get("dynamic_profile") not in SUPPORTED_CONTEXT_PROFILES
    ):
        raise ValueError("unsupported context dynamics profile/operator")
    if (
        type(supplied.get("schedule_horizon", stop)) is not int
        or supplied.get("schedule_horizon", stop) != stop
    ):
        raise ValueError("schedule_horizon must equal the frozen planned stop")
    period = float(base["sample_period_s"])
    enhanced = supplied["dynamic_profile"] == ENHANCED_CONTEXT_PROFILE
    challenge = supplied["dynamic_profile"] == CHALLENGE_CONTEXT_PROFILE
    visible = supplied["dynamic_profile"] == VISIBLE_CONTEXT_PROFILE or challenge
    if challenge and (period != 1 / 60 or math.hypot(*base["translation_xy_px"]) != 96):
        raise ValueError("challenge context requires 60 Hz and baseline translation 96 px")
    rng = random.Random(f"{VISIBLE_CONTEXT_PROFILE if visible else CONTEXT_PROFILE}:{operator}:{seed}")
    if challenge:
        rng = random.Random(f"{CHALLENGE_CONTEXT_PROFILE}:{operator}:{seed}")
    events, clock = [], 0.0
    while clock < (stop - start) * period:
        transition = rng.uniform(0.15, 0.30 if visible else 0.5)
        dwell = rng.uniform(0.35, 0.80) if visible else rng.uniform(1.0, 3.0)
        sign = rng.choice((-1, 1))
        events.append(
            dict(
                start_s=clock,
                transition_s=transition,
                end_s=clock + transition + dwell,
                perpendicular_px=sign
                * rng.uniform(*((32.0, 44.0) if challenge else (24.0, 36.0) if visible else (12.0, 24.0) if enhanced else (8.0, 20.0))),
                rotation_deg=sign
                * rng.uniform(*((4.0, 8.0) if challenge else (3.0, 6.0) if visible else (2.0, 4.0) if enhanced else (1.0, 3.0))),
            )
        )
        clock += transition + dwell
    result = dict(
        base,
        dynamic_profile=supplied["dynamic_profile"],
        schedule_horizon=stop,
        interpolation="bilinear_float64_rigid",
        context_dynamics=dict(
            version=5 if challenge else 4 if visible else 3 if enhanced else 2,
            algorithm="loose_mount_slip_stick_v5" if challenge else "loose_mount_slip_stick_v4" if visible else "loose_mount_slip_stick_v3"
            if enhanced
            else "loose_mount_slip_stick_v2",
            clock="elapsed_source_time_from_first_active_sample",
            excitation="seeded_synthetic_mechanical_events_not_measured",
            evidence_tier="engineering_optical_surrogate_uncalibrated",
            baseline_policy="retain_translation_add_perpendicular_slip",
            transition="cubic_smoothstep",
            events=events,
        ),
    )
    validate_context_schedule(start, stop, result)
    return result


def validate_context_schedule(
    start: int, stop: int, parameters: Mapping[str, Any]
) -> None:
    """Independently check a frozen slip/stick declaration and its bounds."""
    profile = parameters.get("dynamic_profile")
    enhanced = profile == ENHANCED_CONTEXT_PROFILE
    challenge = profile == CHALLENGE_CONTEXT_PROFILE
    visible = profile == VISIBLE_CONTEXT_PROFILE or challenge
    version = 5 if challenge else 4 if visible else 3 if enhanced else 2
    spec = parameters["context_dynamics"]
    period = float(parameters["sample_period_s"])
    from robotactile.kernel.sampling import sampling_factor
    rate = sampling_factor(parameters)
    if (
        profile not in SUPPORTED_CONTEXT_PROFILES
        or spec["version"] != version
        or spec["algorithm"] != f"loose_mount_slip_stick_v{version}"
        or parameters["schedule_horizon"] != stop
        or stop <= start
        or not math.isfinite(period)
        or period <= 0
        or (challenge and (period != 1 / (60 * rate) or math.hypot(*parameters["translation_xy_px"]) != 96))
        or (challenge and (
            spec["clock"] != "elapsed_source_time_from_first_active_sample"
            or spec["excitation"] != "seeded_synthetic_mechanical_events_not_measured"
            or spec["evidence_tier"] != "engineering_optical_surrogate_uncalibrated"
            or spec["baseline_policy"] != "retain_translation_add_perpendicular_slip"
            or spec["transition"] != "cubic_smoothstep"
            or parameters["interpolation"] != "bilinear_float64_rigid"
        ))
    ):
        raise ValueError("invalid context schedule contract")
    clock = 0.0
    horizon = (stop - start) * period
    for event in spec["events"]:
        transition = event["transition_s"]
        dwell = event["end_s"] - event["start_s"] - transition
        slip, angle = event["perpendicular_px"], event["rotation_deg"]
        if (
            not all(math.isfinite(v) for v in event.values())
            or not math.isclose(event["start_s"], clock, rel_tol=0, abs_tol=1e-12)
            or clock >= horizon
            or not 0.15 <= transition <= (0.30 if visible else 0.5)
            or not (0.35 if visible else 1.0) - 1e-12 <= dwell <= (0.80 if visible else 3.0) + 1e-12
            or not (32 if challenge else 24 if visible else 12 if enhanced else 8) <= abs(slip) <= (44 if challenge else 36 if visible else 24 if enhanced else 20)
            or not (4 if challenge else 3 if visible else 2 if enhanced else 1) <= abs(angle) <= (8 if challenge else 6 if visible else 4 if enhanced else 3)
            or slip * angle <= 0
        ):
            raise ValueError("invalid context slip/stick event")
        clock = event["end_s"]
    if clock < horizon:
        raise ValueError("context schedule does not cover frozen horizon")


def pose_at(spec: Mapping[str, Any], elapsed: float) -> tuple[float, float]:
    """Stick poses with bounded smooth slip transitions; no periodic jitter."""
    previous = (0.0, 0.0)
    for event in spec["events"]:
        target = (float(event["perpendicular_px"]), float(event["rotation_deg"]))
        if elapsed <= float(event["end_s"]):
            u = min(1.0, max(0.0, (elapsed - event["start_s"]) / event["transition_s"]))
            weight = u * u * (3.0 - 2.0 * u)
            return tuple(
                a + weight * (b - a) for a, b in zip(previous, target, strict=True)
            )
        previous = target
    return previous


class ContextDynamics:
    def __init__(self, manifest):
        self.manifest = manifest
        self.origins: dict[str, float] = {}
        self.previous: dict[str, float] = {}
        self.last_diagnostics: dict[str, Any] = {}

    def advance(self, record):
        poses = {}
        self.last_diagnostics = {}
        for slot in self.manifest.sensor_slots:
            time = record.provenance_for(slot).source_time_s
            if time is None or not math.isfinite(time):
                raise ValueError("C2 dynamics requires finite source timestamps")
            if time < self.previous.get(slot, time):
                raise ValueError("C2 source time cannot move backwards")
            self.previous[slot] = time
            if not self.manifest.active(record.observation.step_index):
                continue
            origin = self.origins.setdefault(slot, time)
            elapsed = time - origin
            perpendicular, angle = pose_at(
                self.manifest.parameters["context_dynamics"], elapsed
            )
            x, y = map(float, self.manifest.parameters["translation_xy_px"])
            length = math.hypot(x, y)
            dx, dy = x - perpendicular * y / length, y + perpendicular * x / length
            poses[slot] = (dx, dy, angle)
            self.last_diagnostics[slot] = dict(
                elapsed_source_s=elapsed,
                translation_xy_px=[dx, dy],
                rotation_deg=angle,
                baseline_translation_norm_px=length,
                translation_norm_px=math.hypot(dx, dy),
                excitation="seeded_synthetic_mechanical_events_not_measured",
            )
        return poses


def rigid_sample(payload, baseline, pose):
    """Global rigid inverse sampling, with explicit rest-filled missing borders."""
    dx, dy, angle = pose
    height, width = payload.shape[:2]
    yy, xx = np.mgrid[:height, :width].astype(np.float64)
    cx, cy = (width - 1) / 2.0, (height - 1) / 2.0
    angle = math.radians(angle)
    cosine, sine = math.cos(angle), math.sin(angle)
    x, y = xx - cx - dx, yy - cy - dy
    sx, sy = cosine * x + sine * y + cx, -sine * x + cosine * y + cy
    valid = (sx >= 0) & (sx <= width - 1) & (sy >= 0) & (sy <= height - 1)
    # Clamping here only makes invalid gathers safe: invalid output is rest,
    # not edge replication or a hidden correction of the physical transform.
    sx, sy = np.clip(sx, 0, width - 1), np.clip(sy, 0, height - 1)
    x0, y0 = np.floor(sx).astype(int), np.floor(sy).astype(int)
    x1, y1 = np.minimum(x0 + 1, width - 1), np.minimum(y0 + 1, height - 1)
    wx, wy = (sx - x0)[..., None], (sy - y0)[..., None]
    values = (1 - wy) * ((1 - wx) * payload[y0, x0] + wx * payload[y0, x1]) + wy * (
        (1 - wx) * payload[y1, x0] + wx * payload[y1, x1]
    )
    if np.issubdtype(payload.dtype, np.integer):
        values = np.rint(values)
    output = baseline.copy()
    output[valid] = values.astype(payload.dtype)[valid]
    return output, float(1.0 - valid.mean())
