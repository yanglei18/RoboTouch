"""Causal image proxies and bounded anchored state, never force or shear estimates."""

from __future__ import annotations

import math
from typing import Any

import numpy as np

from robotactile.kernel.contracts import Array, ContactPhase
from robotactile.kernel.manifests import FaultManifest
from robotactile.kernel.optical.dynamics import (
    CHALLENGE_DYNAMIC_PROFILE,
    DYNAMIC_PROFILE,
    ENHANCED_DYNAMIC_PROFILE,
    VISIBLE_DYNAMIC_PROFILE,
)


def _translation_scores(
    past: Array, current: Array, past_valid: Array, valid: Array, delta: Array
) -> tuple[float, float]:
    """Bilinear backward sampling, with no wrap and identical valid comparison pixels."""
    h, w = past.shape[:2]
    y, x = np.indices((h, w), dtype=float)
    sx, sy = x - delta[0] * (w - 1), y - delta[1] * (h - 1)
    inside = (sx >= 0) & (sy >= 0) & (sx < w - 1) & (sy < h - 1)
    ix = np.clip(np.floor(sx).astype(int), 0, w - 2)
    iy = np.clip(np.floor(sy).astype(int), 0, h - 2)
    fx, fy = sx - ix, sy - iy
    if past.ndim == 3:
        fx, fy = fx[..., None], fy[..., None]
    common = (
        inside
        & valid
        & past_valid
        & past_valid[iy, ix]
        & past_valid[iy, ix + 1]
        & past_valid[iy + 1, ix]
        & past_valid[iy + 1, ix + 1]
    )
    warped = (1 - fy) * ((1 - fx) * past[iy, ix] + fx * past[iy, ix + 1]) + fy * (
        (1 - fx) * past[iy + 1, ix] + fx * past[iy + 1, ix + 1]
    )
    a, b, c = warped[common], current[common], past[common]
    if not len(a) or np.linalg.norm(b) == 0:
        return 0.0, 0.0
    if past.ndim == 3:
        # Per-channel affine-photometric invariance, on the same comparison
        # pixels for both hypotheses; quantized static brightness changes must
        # beat the unchanged similarity-improvement gate before steering.
        normalized = []
        for pixels in (a, b, c):
            centered = pixels - pixels.mean(axis=0)
            normalized.append(
                centered / np.maximum(np.linalg.norm(centered, axis=0), 1e-12)
            )
        a, b, c = (pixels.ravel() for pixels in normalized)
    return (
        float(a @ b / max(np.linalg.norm(a) * np.linalg.norm(b), 1e-12)),
        float(c @ b / max(np.linalg.norm(c) * np.linalg.norm(b), 1e-12)),
    )


def _photometric_stationary(past: Array, current: Array, common: Array) -> bool:
    """Reject a zero-displacement per-channel affine illumination explanation.

    Fit on clean fields, before rest subtraction, thresholding or centroiding.
    The tolerance only absorbs floating-point roundoff; it is not a motion gate
    or a claim to identify illumination under sensor noise/quantization.
    """
    a, b = past[common], current[common]
    if not len(a):
        return False
    centered = a - a.mean(axis=0)
    variance = np.sum(centered * centered, axis=0)
    covariance = np.sum(centered * (b - b.mean(axis=0)), axis=0)
    gain = np.divide(
        covariance, variance, out=np.zeros_like(variance), where=variance > 1e-24
    )
    prediction = centered * gain + b.mean(axis=0)
    return bool(np.all(gain >= -1e-10) and np.max(np.abs(prediction - b)) <= 1e-10)


def _window_motion(
    old: dict[str, Any],
    weights: Array,
    valid: Array,
    centroid: Array,
    now: float,
    spec: dict[str, Any],
    field: Array,
) -> tuple[Array, float]:
    """Past-only bounded baseline; require present-frame shape motion in its direction."""
    if now - old["time"] > spec["motion_history_max_s"]:
        return np.zeros(2), 0.0
    recent = centroid - np.asarray(old["centroid"])
    # An unchanged/brightness-scaled frame or a stop cannot borrow old displacement.
    if np.linalg.norm(recent) <= 1e-12:
        return np.zeros(2), 0.0
    recent_score, recent_static = _translation_scores(
        old["field"], field, old["valid"], valid, recent
    )
    if recent_score < spec["motion_similarity_min"] or recent_score <= recent_static:
        return np.zeros(2), 0.0
    candidates = [old] + list(reversed(old.get("motion_history", [])))
    for sample in candidates:
        age = now - sample["time"]
        if sample is not old and not (
            spec["motion_history_min_s"] <= age <= spec["motion_history_max_s"]
        ):
            continue
        delta = centroid - np.asarray(sample["centroid"])
        distance = float(np.linalg.norm(delta))
        if not spec["motion_floor"] < distance <= spec["motion_limit"]:
            continue
        if float(delta @ recent) <= 0:
            continue
        score, static = _translation_scores(
            sample["field"], field, sample["valid"], valid, delta
        )
        if (
            score >= spec["motion_similarity_min"]
            and score > static + spec["motion_similarity_improvement"]
        ):
            return delta, age
    return np.zeros(2), 0.0


class ContactDynamics:
    """Zero state at the first active delivery; callers do not prewarm before onset.

    The first credible motion initializes heading. Later headings use shortest
    wrapped-angle relaxation; an exact 180-degree tie turns counterclockwise.
    """

    def __init__(self) -> None:
        self.previous: dict[str, dict[str, Any]] = {}

    def update(
        self,
        manifest: FaultManifest,
        slot: str,
        field: Array,
        baseline: Array,
        supported: Array,
        phase: ContactPhase,
        time_s: float,
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        p, op = manifest.parameters, manifest.operator_id
        spec = p["dynamics"]
        v5 = p.get("dynamic_profile") == CHALLENGE_DYNAMIC_PROFILE
        v4 = p.get("dynamic_profile") in {
            VISIBLE_DYNAMIC_PROFILE,
            CHALLENGE_DYNAMIC_PROFILE,
        }
        v3 = p.get("dynamic_profile") in {
            ENHANCED_DYNAMIC_PROFILE,
            VISIBLE_DYNAMIC_PROFILE,
            CHALLENGE_DYNAMIC_PROFILE,
        }
        v2 = p.get("dynamic_profile") in {
            DYNAMIC_PROFILE,
            ENHANCED_DYNAMIC_PROFILE,
            VISIBLE_DYNAMIC_PROFILE,
            CHALLENGE_DYNAMIC_PROFILE,
        }
        h, w = field.shape[:2]
        if min(h, w) < 2:
            raise ValueError("contact proxy requires at least two pixels per side")
        template = p.get("spatial_calibration", {}).get("slots", {}).get(slot)
        if op.startswith("F3_") and template is None:
            raise ValueError("dynamic F3 requires per-slot ranked spatial calibration")
        anchor = (
            template["center_xy"]
            if template
            else spec.get("anchor_xy", p.get("center_xy", [0.5, 0.5]))
        )
        yy, xx = np.mgrid[:h, :w]
        # Driver is local to the frozen defect, never a global centroid tracker.
        local = (
            (xx / (w - 1) - anchor[0]) ** 2 + (yy / (h - 1) - anchor[1]) ** 2
        ) <= float(spec["local_proxy_radius_fraction"]) ** 2
        valid = local & supported
        reliability = float(np.count_nonzero(valid) / max(1, np.count_nonzero(local)))
        magnitude = np.linalg.norm(field - baseline, axis=-1)
        weights = np.where(valid & (magnitude > spec["proxy_floor"]), magnitude, 0.0)
        total = float(weights.sum())
        contact = phase in {ContactPhase.ONSET, ContactPhase.SUSTAINED}
        credible = contact and reliability >= spec["minimum_support"] and total > 0
        centroid = np.array(
            [
                float((weights * xx / (w - 1)).sum()),
                float((weights * yy / (h - 1)).sum()),
            ]
        ) / max(total, 1e-12)
        proxy = (
            min(1.0, total / max(1, np.count_nonzero(local)) / spec["proxy_scale"])
            if credible
            else 0.0
        )
        old = self.previous.get(slot)
        dt = 0.0 if old is None else time_s - old["time"]
        if dt < 0 or not math.isfinite(time_s):
            raise ValueError(
                "contact dynamics require finite non-decreasing source time"
            )
        strength = float(old["strength"]) if old else 0.0
        maturity = float(old.get("contact_maturity", 0.0)) if old else 0.0
        drag = np.array(old["drag"] if old else [0.0, 0.0])
        boundary_displacement = (
            float(old.get("boundary_displacement", 0.0)) if old else 0.0
        )
        tangent_offset = float(old.get("tangent_offset", 0.0)) if old else 0.0
        direction = np.array(old["direction"] if old else [1.0, 0.0])
        direction_initialized = bool(old and old.get("direction_initialized", False))
        motion = np.zeros(2)
        motion_reliable = False
        motion_baseline_s = 0.0
        photometric_stationary = bool(
            v3
            and old
            and dt > 0
            and _photometric_stationary(old["field"], field, old["valid"] & valid)
        )
        history_continuous = False
        recent_step = np.zeros(2)
        if v3 and credible and old and old["credible"] and dt > 0:
            recent_step = centroid - np.asarray(old["centroid"])
            current_moved, current_held = _translation_scores(
                old["field"], field, old["valid"], valid, recent_step
            )
            history_continuous = bool(
                not photometric_stationary
                and np.linalg.norm(recent_step) > 1e-12
                and current_moved >= spec["motion_similarity_min"]
                and current_moved > current_held
                and float(recent_step @ np.asarray(old.get("recent_step", recent_step)))
                > 0
            )
            if not photometric_stationary:
                motion, motion_baseline_s = _window_motion(
                    old if history_continuous else dict(old, motion_history=[]),
                    weights,
                    valid,
                    centroid,
                    time_s,
                    spec,
                    field,
                )
            motion_reliable = bool(np.linalg.norm(motion) > 0)
        if not v3 and credible and old and old["credible"] and dt > 0:
            delta = centroid - np.asarray(old["centroid"])
            distance = float(np.linalg.norm(delta))
            # Constant frames and illumination-only amplitude changes cannot steer geometry.
            motion_reliable = spec["motion_floor"] < distance <= spec["motion_limit"]
            if motion_reliable:
                dx, dy = np.rint(delta * [w - 1, h - 1]).astype(int)
                past = old["weights"]
                shifted = np.roll(past, (dy, dx), axis=(0, 1))
                denominator = max(
                    float(np.linalg.norm(past) * np.linalg.norm(weights)), 1e-12
                )
                similarity = float(np.sum(shifted * weights)) / denominator
                stationary = float(np.sum(past * weights)) / denominator
                motion_reliable = (
                    similarity >= spec["motion_similarity_min"]
                    and similarity > stationary + spec["motion_similarity_improvement"]
                )
            if motion_reliable:
                motion = delta
        if dt > 0 and (credible or v2):
            tau = (
                spec["state_tau_s"]
                if credible
                else spec.get("release_tau_s", spec["state_tau_s"])
            )
            alpha = -math.expm1(-dt / float(tau))
            strength += alpha * (proxy - strength)
            if v2 and op.startswith("F5_"):
                maturity += alpha * (float(credible) - maturity)
            if v2:
                target_drag = (
                    motion
                    / max(float(np.linalg.norm(motion)), 1e-12)
                    * float(spec.get("maximum_drag_bend_fraction", 0.075))
                    if motion_reliable
                    else np.zeros(2)
                )
                drag_alpha = (
                    -math.expm1(-dt / float(spec["release_tau_s"]))
                    if v3 and not motion_reliable
                    else alpha
                )
                drag += drag_alpha * (target_drag - drag)
                if v4 and op.startswith("F3_"):
                    dominant_motion = float(motion[int(np.argmax(np.abs(motion)))])
                    boundary_target = (
                        math.copysign(
                            float(spec["maximum_drag_bend_fraction"]), dominant_motion
                        )
                        if motion_reliable
                        else 0.0
                    )
                    boundary_displacement += drag_alpha * (
                        boundary_target - boundary_displacement
                    )
                    if v5:
                        tangent = np.array([1.0, float(template["slope"])])
                        tangent /= np.linalg.norm(tangent)
                        tangent_target = (
                            float(spec["maximum_tangent_offset_fraction"])
                            * float(motion @ tangent)
                            / max(float(np.linalg.norm(motion)), 1e-12)
                            if motion_reliable
                            else 0.0
                        )
                        tangent_alpha = -math.expm1(
                            -dt
                            / float(
                                spec["tangent_tau_s"]
                                if motion_reliable
                                else spec["release_tau_s"]
                            )
                        )
                        tangent_offset += tangent_alpha * (
                            tangent_target - tangent_offset
                        )
            if motion_reliable:
                if not v2:
                    drag = np.clip(drag + motion, -0.015, 0.015)
                target_angle = math.atan2(motion[1], motion[0])
                if direction_initialized or v2:
                    angle = math.atan2(direction[1], direction[0])
                    difference = math.atan2(
                        math.sin(target_angle - angle), math.cos(target_angle - angle)
                    )
                    if math.isclose(
                        abs(difference), math.pi, rel_tol=0.0, abs_tol=1e-12
                    ):
                        difference = math.pi
                    direction_alpha = (
                        -math.expm1(-dt / float(spec["direction_tau_s"]))
                        if v4 and op.startswith("F5_")
                        else alpha
                    )
                    target_angle = angle + direction_alpha * difference
                direction = np.array([math.cos(target_angle), math.sin(target_angle)])
                direction_initialized = True
        # Duplicate timestamp must not refresh derivative history or causal state.
        if old is None or dt > 0:
            self.previous[slot] = dict(
                time=time_s,
                strength=strength,
                contact_maturity=maturity,
                drag=drag.tolist(),
                direction=direction.tolist(),
                direction_initialized=direction_initialized,
                centroid=centroid.tolist(),
                credible=credible,
                weights=weights.copy(),
            )
            if v3:
                history = (
                    []
                    if not history_continuous
                    else [
                        item
                        for item in old.get("motion_history", [])
                        if time_s - item["time"] <= spec["motion_history_max_s"]
                    ]
                )
                if credible:
                    history.append(
                        dict(
                            time=time_s,
                            centroid=centroid.tolist(),
                            weights=weights.copy(),
                            field=field.copy(),
                            valid=valid.copy(),
                        )
                    )
                self.previous[slot].update(
                    field=field.copy(),
                    recent_step=recent_step.copy(),
                    valid=valid.copy(),
                    motion_history=history[-int(spec["motion_history_max_frames"]) :],
                )
            if v4 and op.startswith("F3_"):
                self.previous[slot]["boundary_displacement"] = boundary_displacement
                if v5:
                    self.previous[slot]["tangent_offset"] = tangent_offset
        if op.startswith("F2_"):
            state = dict(
                center_xy=list(anchor),
                aspect=1.0 + 0.05 * strength,
                lobe=0.0,
                radius_scale=0.9 + 0.1 * strength,
                loss_scale=0.8 + 0.2 * strength,
            )
        elif op.startswith("F3_"):
            state = dict(
                center_xy=list(anchor),
                slope=float(template["slope"]) + 0.08 * strength,
                bend=[0.02 * strength + float(drag[0]), float(drag[1])],
                width_wave=0.1 * strength,
                area_fraction=float(
                    template["area_fractions"][(manifest.severity_level - 1) // 2]
                ),
            )
        else:
            state = dict(
                center_xy=list(anchor),
                aspect=1.0,
                angle=float(math.atan2(direction[1], direction[0])),
                displacement_fraction=float(p["displacement_fraction"])
                * (0.8 + 0.2 * strength),
                support_radius_fraction=float(p["support_radius_fraction"]),
                minimum_image_side=48,
            )
        diagnostic = dict(
            source_time_s=time_s,
            dt_s=dt,
            proxy=proxy,
            reliability=reliability,
            driver_available=credible,
            motion_reliable=motion_reliable,
            motion_xy=motion.tolist(),
            strength=strength,
            state=state,
            driver="clean_local_rgb_rest_residual_proxy",
        )
        if v2:
            if op.startswith("F2_"):
                state.update(
                    aspect=1.0,
                    radius_scale=1.0,
                    loss_scale=1.0,
                    preserve_baseline=True,
                    strength=strength,
                    added_area_fraction=float(spec["added_area_fraction"]),
                )
            elif op.startswith("F3_"):
                state.update(
                    slope=float(template["slope"]),
                    bend=drag.tolist(),
                    width_wave=0.0,
                    permanent_core=True,
                    baseline_slope=float(template["slope"]),
                )
                if "f3_intensity_variant" in p:
                    state["maximum_drag_bend_fraction"] = float(
                        spec["maximum_drag_bend_fraction"]
                    )
                if v4:
                    state.update(
                        boundary_renderer=spec["boundary_renderer"],
                        boundary_displacement_fraction=boundary_displacement,
                        tangential_width_fraction=float(
                            spec["tangential_width_fraction"]
                        ),
                        maximum_added_area_fraction=float(
                            spec["maximum_added_area_fraction"]
                        ),
                    )
                    if v5:
                        state["tangent_offset_fraction"] = tangent_offset
            else:
                state["require_interior"] = True
                state["displacement_fraction"] = float(p["displacement_fraction"]) * (
                    (
                        1
                        + (float(spec["mature_peak_gain_fraction"]) if v3 else 0.1)
                        * strength
                    )
                    * maturity
                )
                state["contact_maturity"] = maturity
                if v5:
                    state.update(
                        radial_taper_exponent=spec["radial_taper_exponent"],
                        radial_gradient_bound=spec["radial_gradient_bound"],
                    )
            diagnostic["evidence_tier"] = spec["evidence_tier"]
        if v3:
            diagnostic["photometric_stationary"] = photometric_stationary
            diagnostic["motion_baseline_s"] = motion_baseline_s
            diagnostic["motion_history_frames"] = len(
                self.previous[slot]["motion_history"]
            )
        return state, diagnostic
