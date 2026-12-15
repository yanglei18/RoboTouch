"""Optical-profile equations and observable witnesses, independent of delivery.

The reference evaluates fields directly; it never calls OpticalDelivery or a
streaming session. Shared marker extraction is an image primitive, not evidence
that the estimated optical field is physically calibrated.
"""

from __future__ import annotations

import logging
import math
from collections.abc import Mapping, Sequence
from typing import Any

import numpy as np

from robotactile.kernel.contracts import (
    Array,
    ContactPhase,
    EvaluationRecord,
    canonical_hash,
)
from robotactile.kernel.manifests import FaultManifest
from robotactile.kernel.optical.dynamics import (
    CHALLENGE_DYNAMIC_PROFILE,
    DYNAMIC_PROFILE,
    ENHANCED_DYNAMIC_PROFILE,
    SUPPORTED_DYNAMIC_PROFILES,
    VISIBLE_DYNAMIC_PROFILE,
)
from robotactile.kernel.optical.fields import (
    OpticalHistorySupportError,
    marker_mask,
    optical_field,
    optical_field_support,
    spatial_weight,
)
from robotactile.kernel.optical.stress_templates import ranked_spatial_mask
from robotactile.kernel.rest_references import RestReferenceBundle

LOGGER = logging.getLogger(__name__)


def _f4_area_reference(manifest: FaultManifest, slot: str, elapsed: float) -> float:
    """Independent piecewise reference; does not call production trajectory."""
    visible_area = (
        manifest.parameters["f4_area_profile"] == "intermittent_boundary_50_90_v2"
    )
    challenge_area = (
        manifest.parameters["f4_area_profile"] == "intermittent_boundary_50_90_v3"
    )
    maximum = 0.90 if visible_area or challenge_area else 0.80
    timing = (
        (("dwell", 0.15, 0.10), ("transition", 0.30, 0.25))
        if visible_area
        else (("dwell", 0.15, 0.20), ("transition", 1.0, 0.60))
    )
    boundary = 0.0
    halfcycle = 0
    while True:
        if challenge_area:
            timing = (
                ("dwell", 0.10, 0.10) if halfcycle % 2 == 0 else ("dwell", 0.40, 0.40),
                ("transition", 0.25, 0.20),
            )
        values = []
        for kind, minimum, width in timing:
            key = {
                "profile": manifest.parameters["f4_area_profile"],
                "seed": manifest.operator_seed,
                "slot": slot,
                "halfcycle": halfcycle,
                "kind": kind,
            }
            values.append(
                minimum + width * int(canonical_hash(key)[:16], 16) / ((1 << 64) - 1)
            )
        dwell, duration = values
        rising = halfcycle % 2 == 0
        initial = 0.50 if rising else maximum
        if elapsed <= boundary + dwell:
            return initial
        end = boundary + dwell + duration
        if elapsed <= end:
            u = (elapsed - boundary - dwell) / duration
            delta = (0.40 if visible_area or challenge_area else 0.30) * (
                3 * u**2 - 2 * u**3
            )
            return max(
                0.50, min(maximum, initial + delta if rising else initial - delta)
            )
        boundary = end
        halfcycle += 1


def measure_optical(
    clean: Sequence[EvaluationRecord],
    delivered: Sequence[EvaluationRecord],
    manifest: FaultManifest,
    rest: RestReferenceBundle | None,
) -> tuple[bool, float, str, dict[str, float], tuple[str, ...]]:
    p = manifest.parameters
    op = manifest.operator_id
    dynamic = p.get("dynamic_profile") in SUPPORTED_DYNAMIC_PROFILES
    v2 = p.get("dynamic_profile") in {
        DYNAMIC_PROFILE,
        ENHANCED_DYNAMIC_PROFILE,
        VISIBLE_DYNAMIC_PROFILE,
        CHALLENGE_DYNAMIC_PROFILE,
    }
    fullframe = p.get("marker_policy") == "occlude_including_markers_v1"
    raw_rest_variant = p.get("response_variant") == "dead_core_raw_rest_v1"
    fixed_plateau = p.get("response_variant") == "baseline_fixed_plateau_v1"
    raw_scar = p.get("response_variant") == "scar_raw_rgb_v2"
    raw_memory = p.get("response_variant") == "memory_raw_rest_residual_v2"
    plateau_samples = low_response_samples = unsupported_preserved = 0
    exact_response_mismatches = dead_core_pixels = 0
    area_dynamic = "f4_area_profile" in p
    matched = True
    marker_changes = outside_changes = changed = eligible = 0
    response_marker_changes = 0
    before = after = 0.0
    release_count = local_unloading_sample_count = 0
    contact_samples = local_samples = core_samples = above_knee_samples = 0
    residual_witness_samples = 0
    core_energy = core_projection = 0.0
    failures: list[str] = []
    errors = []
    first_f6_mismatch: tuple[int, str] | None = None
    observed_marker_pixels = occluded_marker_pixels = clipped_elements = 0
    contact_response_pixels = covered_response_pixels = 0
    history_imputed_pixels = history_rest_pixels = history_hold_pixels = 0
    requested_areas: list[float] = []
    rasterized_areas: list[float] = []
    visible_added_areas: list[float] = []
    visible_mask_changes: list[float] = []
    for slot in manifest.sensor_slots:
        baseline = (
            (rest.payload_for(slot).astype(np.float64) / 255 if raw_memory
             else optical_field(rest.payload_for(slot), p["optical"])[0])
            if rest is not None
            and not fullframe
            and op != "F1_global_response_drift"
            and (dynamic or op != "F5_contact_shape_distortion")
            else None
        )
        history: Array | None = None
        slow_history: Array | None = None
        fast_history: Array | None = None
        history_support: Array | None = None
        last_valid_field: Array | None = None
        field_seen: Array | None = None
        last_time: float | None = None
        origin_time: float | None = None
        trajectory_time: float | None = None
        contact_history: dict[str, Any] = {}
        ramp_end: float | None = None
        previous_surface_mask: Array | None = None
        for i, (source, output) in enumerate(zip(clean, delivered, strict=False)):
            payload = source.observation.sensor(slot).payload
            actual = output.observation.sensor(slot).payload
            if payload is None or actual is None:
                matched = False
                continue
            phase = source.provenance_for(slot).phase
            state: Mapping[str, Any] = p
            if dynamic or area_dynamic:
                raw_time = source.provenance_for(slot).source_time_s
                if raw_time is None or not math.isfinite(float(raw_time)):
                    raise ValueError(
                        "dynamic optical reference requires finite source times"
                    )
                now = float(raw_time)
                if trajectory_time is not None and now < trajectory_time:
                    raise ValueError(
                        "dynamic optical source times must be non-decreasing"
                    )
                if origin_time is None and (not area_dynamic or manifest.active(i)):
                    origin_time = now
                trajectory_time = now
            active = manifest.active(i)
            if op in {"F5_contact_shape_distortion", "F7_high_load_saturation"}:
                active = active and phase in {
                    ContactPhase.ONSET,
                    ContactPhase.SUSTAINED,
                }
            if active and phase in {ContactPhase.ONSET, ContactPhase.SUSTAINED}:
                contact_samples += 1
            if not active and op != "F6_history_residual_imprint":
                if dynamic and op.startswith("F5_") and manifest.active(i):
                    if baseline is None:
                        raise ValueError("contact dynamics reference requires rest")
                    _, contact_history = _contact_reference(
                        payload, baseline, phase, now, manifest, slot, contact_history
                    )
                continue
            if dynamic and op.startswith(("F2_", "F3_", "F5_")):
                if baseline is None:
                    raise ValueError("contact dynamics reference requires rest")
                state, contact_history = _contact_reference(
                    payload, baseline, phase, now, manifest, slot, contact_history
                )
            current = payload.astype(np.float64) / 255.0
            markers = np.zeros(payload.shape[:2], dtype=bool)
            if fullframe:
                area = float(p["occluded_area_fraction"])
                if area_dynamic:
                    area = _f4_area_reference(manifest, slot, now - origin_time)
                mask = ranked_spatial_mask(
                    payload.shape,
                    tuple(p["center_xy"]),
                    area,
                )
                if area_dynamic:
                    requested_areas.append(area)
                    rasterized_areas.append(float(np.mean(mask)))
                # Full-frame occlusion does not reconstruct marker-free shading.
                # Counting the same marker mask must not impose the separate
                # inpainting-support precondition used by residual operators.
                if (
                    payload.dtype != np.uint8
                    or payload.ndim != 3
                    or payload.shape[-1] != 3
                ):
                    raise ValueError("optical_marker_v1 requires uint8 HWC RGB")
                observed_markers = marker_mask(payload, p["optical"])
                observed_marker_pixels += int(np.count_nonzero(observed_markers))
                occluded_marker_pixels += int(np.count_nonzero(observed_markers & mask))
                expected = current.copy()
                expected[mask] = np.asarray(p["fill_rgb"], dtype=float) / 255.0
                outside_changes += int(
                    np.count_nonzero(np.any(actual != payload, axis=-1) & ~mask)
                )
            elif op == "F1_global_response_drift":
                q = (i + 1 - manifest.start_index) / (
                    int(
                        p.get(
                            "rise_duration_frames",
                            manifest.stop_index - manifest.start_index,
                        )
                    )
                )
                q = min(q, 1.0)
                if dynamic:
                    if q >= 1 and ramp_end is None:
                        ramp_end = now
                    state = _response_reference(
                        manifest,
                        slot,
                        max(0.0, now - (ramp_end if ramp_end is not None else now)),
                    )
                expected = current * (
                    (1 - q) + q * np.asarray(state["target_gain_rgb"])
                ) + q * np.asarray(state["target_offset_rgb"])
            elif op == "F5_contact_shape_distortion":
                expected = (
                    _dynamic_warp_reference(
                        payload, state, int(p["dynamics"]["minimum_image_side"])
                    )
                    if dynamic
                    else _warp_reference(payload, manifest)
                ) / 255.0
            else:
                field, markers, supported = optical_field_support(payload, p["optical"])
                if op == "F3_persistent_surface_artifact":
                    yy, xx = np.mgrid[: payload.shape[0], : payload.shape[1]]
                    line = float(p["scar_slope"]) * xx + payload.shape[0] * float(
                        p["scar_intercept_fraction"]
                    )
                    weight = np.exp(
                        -((yy - line) ** 2) / (2 * float(p["scar_half_width_px"]) ** 2)
                    )
                    if p.get("scar_template_version") == "ranked_band_v1":
                        template = (
                            p.get("spatial_calibration", {}).get("slots", {}).get(slot)
                        )
                        center = (
                            tuple(template["center_xy"]) if template else (0.5, 0.5)
                        )
                        slope = float(template["slope"]) if template else 0.45
                        fraction = (
                            float(
                                template["area_fractions"][
                                    (manifest.severity_level - 1) // 2
                                ]
                            )
                            if template
                            else float(p["target_contact_coverage"])
                        )
                        weight = (
                            _dynamic_mask_reference(payload.shape, state, fraction)
                            if dynamic
                            else ranked_spatial_mask(
                                payload.shape, center, fraction, slope=slope
                            )
                        )
                        if p.get("dynamic_profile") in {
                            VISIBLE_DYNAMIC_PROFILE,
                            CHALLENGE_DYNAMIC_PROFILE,
                        }:
                            core_mask = ranked_spatial_mask(
                                payload.shape,
                                tuple(state["center_xy"]),
                                fraction,
                                slope=state["baseline_slope"],
                            )
                            visible_added_areas.append(
                                float(np.mean(weight & ~core_mask))
                            )
                            if previous_surface_mask is not None:
                                visible_mask_changes.append(
                                    float(np.mean(weight ^ previous_surface_mask))
                                )
                            previous_surface_mask = weight.copy()
                        if baseline is not None:
                            contact_response = (~markers) & (
                                np.linalg.norm(field - baseline, axis=-1) > 2 / 255
                            )
                            contact_response_pixels += int(
                                np.count_nonzero(contact_response)
                            )
                            covered_response_pixels += int(
                                np.count_nonzero(contact_response & weight)
                            )
                    expected = field + weight[..., None] * np.asarray(p["rgb_delta"])
                    if raw_scar:
                        expected = current + weight[..., None] * np.asarray(p["rgb_delta"])
                        outside_changes += int(np.count_nonzero(
                            np.any(actual != payload, axis=-1) & (weight == 0)
                        ))
                else:
                    if baseline is None:
                        raise ValueError("optical response measurement requires rest")
                    residual = field - baseline
                    if op in {
                        "F2_spatial_sensitivity_loss",
                        "F4_local_nonresponsive_patch",
                    }:
                        weight = spatial_weight(
                            payload.shape, p, dead_patch=op.startswith("F4")
                        )
                        gain = 1 - weight * (
                            1 if op.startswith("F4") else 1 - float(p["retained_gain"])
                        )
                        if dynamic and op.startswith("F2"):
                            radius = _dynamic_patch_radius_reference(
                                payload.shape, state
                            )
                            scale = float(state["radius_scale"]) / float(
                                state["aspect"]
                            )
                            phase_fraction = np.clip(
                                (radius - float(p["core_radius_fraction"]) * scale)
                                / (
                                    (
                                        float(p["support_radius_fraction"])
                                        - float(p["core_radius_fraction"])
                                    )
                                    * scale
                                ),
                                0,
                                1,
                            )
                            weight = (1 + np.cos(np.pi * phase_fraction)) / 2
                            if v2:
                                original = spatial_weight(
                                    payload.shape, p, dead_patch=False
                                )
                                outer = float(p["support_radius_fraction"])
                                extra = outer * (
                                    math.sqrt(1 + state["added_area_fraction"]) - 1
                                )
                                coordinate = (radius - outer) / max(extra, 1e-12)
                                fringe = np.where(
                                    (coordinate > 0) & (coordinate < 1),
                                    (1 - np.cos(2 * np.pi * coordinate)) / 2,
                                    0.0,
                                )
                                weight = original + state["strength"] * fringe
                            gain = 1 - weight * (1 - float(p["retained_gain"])) * float(
                                state["loss_scale"]
                            )
                        expected = baseline + gain[..., None] * residual
                        if raw_rest_variant:
                            raw_baseline = (
                                rest.payload_for(slot).astype(np.float64) / 255
                            )
                            original_weight = spatial_weight(
                                payload.shape, p, dead_patch=False
                            )
                            retained = float(p["peripheral_retained_gain"])
                            raw_gain = 1 - (
                                (1 - retained) * weight + retained * original_weight
                            )
                            expected = raw_baseline + raw_gain[..., None] * (
                                current - raw_baseline
                            )
                            dead_core = original_weight == 1
                            dead_core_pixels += int(np.count_nonzero(dead_core))
                            exact_response_mismatches += int(
                                np.count_nonzero(
                                    actual[dead_core]
                                    != rest.payload_for(slot)[dead_core]
                                )
                            )
                        if phase in {ContactPhase.ONSET, ContactPhase.SUSTAINED}:
                            # Two normalized RGB quanta: a measurement floor, not force.
                            signal = (~markers) & (
                                np.linalg.norm(residual, axis=-1) > 2 / 255
                            )
                            local_samples += int(
                                np.count_nonzero(signal & (weight > 0))
                            )
                            core = signal & (weight >= 1 - 1e-12)
                            core_samples += int(np.count_nonzero(core))
                            actual_residual = actual.astype(np.float64) / 255 - baseline
                            core_energy += float(np.sum(residual[core] ** 2))
                            core_projection += float(
                                np.sum(residual[core] * actual_residual[core])
                            )
                        outside_changes += int(
                            np.count_nonzero(
                                np.any(actual != payload, axis=-1) & (weight == 0)
                            )
                        )
                    elif op == "F6_history_residual_imprint":
                        if raw_memory:
                            baseline = rest.payload_for(slot).astype(np.float64) / 255
                            field = current
                            residual = current - baseline
                            supported = np.ones(payload.shape[:2], dtype=bool)
                        raw_time = source.provenance_for(slot).source_time_s
                        if raw_time is None:
                            raise ValueError(
                                "F6 measurement requires source timestamps"
                            )
                        now = float(raw_time)
                        dt = (
                            now - (now - float(p["sample_period_s"]))
                            if last_time is None
                            else now - last_time
                        )
                        if dt < 0 or not math.isfinite(dt):
                            raise ValueError(
                                "F6 source time must be finite and non-decreasing"
                            )
                        if p.get("missing_history_policy") == "causal_hold_rest_v1":
                            # Independently reconstruct the explicitly authorized
                            # causal hold/rest rule; never call production delivery.
                            if last_valid_field is None:
                                last_valid_field = baseline.copy()
                                field_seen = np.zeros(payload.shape[:2], dtype=bool)
                            assert field_seen is not None
                            missing = ~supported
                            history_imputed_pixels += int(np.count_nonzero(missing))
                            history_rest_pixels += int(
                                np.count_nonzero(missing & ~field_seen)
                            )
                            history_hold_pixels += int(
                                np.count_nonzero(missing & field_seen)
                            )
                            held_field = last_valid_field.copy()
                            held_field[supported] = field[supported]
                            if dt > 0 or not dynamic:
                                last_valid_field = held_field.copy()
                                field_seen |= supported
                            field = held_field
                            residual = field - baseline
                            supported = np.ones(payload.shape[:2], dtype=bool)
                        if history_support is None:
                            history_support = np.ones(payload.shape[:2], dtype=bool)
                        if dt > 0:
                            history_support = history_support & supported
                        unsupported_visible = ~markers & ~history_support
                        if active and np.any(unsupported_visible):
                            raise OpticalHistorySupportError(
                                slot, i, int(np.count_nonzero(unsupported_visible))
                            )
                        if history is None:
                            history = np.zeros_like(residual)
                        if v2 and fast_history is not None:
                            history = fast_history
                        loading = np.linalg.norm(
                            residual, axis=-1, keepdims=True
                        ) > np.linalg.norm(history, axis=-1, keepdims=True)
                        tau = np.where(
                            loading,
                            float(state["buildup_tau_s"]),
                            float(state["recovery_tau_s"]),
                        )
                        decay = np.exp(-dt / tau)
                        history = decay * history + (1 - decay) * residual
                        if v2:
                            fast_history = history.copy()
                            if slow_history is None:
                                slow_history = np.zeros_like(residual)
                            slow_load = np.linalg.norm(
                                residual, axis=-1, keepdims=True
                            ) > np.linalg.norm(slow_history, axis=-1, keepdims=True)
                            slow_decay = np.exp(
                                -dt
                                / np.where(
                                    slow_load,
                                    p["buildup_tau_s"],
                                    p["dynamics"]["slow_recovery_tau_s"],
                                )
                            )
                            slow_history = (
                                slow_decay * slow_history + (1 - slow_decay) * residual
                            )
                            share = p["dynamics"]["slow_history_fraction"]
                            history = (1 - share) * history + share * slow_history
                        last_time = now
                        expected = (
                            baseline
                            + residual * (1 - float(state["history_mix"]))
                            + history * float(state["history_mix"])
                        )
                    elif op == "F7_high_load_saturation":
                        norm = np.sqrt(np.sum(residual**2, axis=2))
                        knee = float(p["response_knee"])
                        width = knee * float(p["plateau_width_ratio"])
                        ratio = np.ones_like(norm)
                        above = norm > knee
                        above_knee_samples += int(
                            np.count_nonzero(
                                above
                                & ~markers
                                & (supported if fixed_plateau else True)
                            )
                        )
                        target = knee + width - width**2 / (width + norm[above] - knee)
                        ratio[above] = target / norm[above]
                        expected = baseline + residual * ratio[..., None]
                        if fixed_plateau:
                            raw_baseline = (
                                rest.payload_for(slot).astype(np.float64) / 255
                            )
                            endpoint = raw_baseline + float(
                                p["plateau_headroom_fraction"]
                            ) * (1 - raw_baseline)
                            position = np.clip(
                                (norm - knee) / float(p["response_transition_width"]),
                                0,
                                1,
                            )
                            position[~supported] = 0
                            coefficient = 3 * position**2 - 2 * position**3
                            expected = (
                                1 - coefficient[..., None]
                            ) * current + coefficient[..., None] * endpoint
                            plateau_samples += int(np.count_nonzero(position == 1))
                            low_response_samples += int(
                                np.count_nonzero((norm <= knee) & supported)
                            )
                            unsupported_preserved += int(np.count_nonzero(~supported))
                            plateau_u8 = np.rint(np.clip(endpoint, 0, 1) * 255).astype(
                                np.uint8
                            )
                            exact_response_mismatches += int(
                                np.count_nonzero(
                                    actual[position == 1] != plateau_u8[position == 1]
                                )
                            )
                            exact_response_mismatches += int(
                                np.count_nonzero(
                                    actual[position == 0] != payload[position == 0]
                                )
                            )
                    else:
                        raise KeyError(op)
            if not active:
                continue
            expected_u8 = np.rint(np.clip(expected, 0, 1) * 255).astype(np.uint8)
            if not (raw_rest_variant or fixed_plateau or raw_scar or raw_memory):
                expected_u8[markers] = payload[markers]
            # Different arithmetic order may differ by one quantization unit.
            error = int(
                np.abs(actual.astype(np.int16) - expected_u8.astype(np.int16)).max()
            )
            errors.append(error)
            if (
                op == "F6_history_residual_imprint"
                and error > 1
                and (first_f6_mismatch is None or i < first_f6_mismatch[0])
            ):
                first_f6_mismatch = (i, slot)
            matched = matched and error <= (0 if fullframe else 1)
            if not (raw_rest_variant or fixed_plateau or raw_scar or raw_memory):
                marker_changes += int(
                    np.count_nonzero(actual[markers] != payload[markers])
                )
            else:
                response_marker_changes += int(
                    np.count_nonzero(actual[markers] != payload[markers])
                )
            changed += int(np.count_nonzero(np.any(actual != payload, axis=-1)))
            eligible += payload.shape[0] * payload.shape[1]
            clipped_elements += int(np.count_nonzero((actual == 0) | (actual == 255)))
            if baseline is not None:
                valid = np.ones_like(markers) if raw_memory else ~markers
                if op == "F6_history_residual_imprint":
                    # F6 is witnessed at locally unloading pixels.  A task may
                    # keep holding the object through its terminal state, so a
                    # global RELEASE phase is useful diagnostic metadata but is
                    # not a prerequisite for a valid history-imprint witness.
                    if phase == ContactPhase.RELEASE:
                        release_count += 1
                    clean_norm = np.linalg.norm(current - baseline, axis=-1)
                    actual_norm = np.linalg.norm(
                        actual.astype(np.float64) / 255 - baseline, axis=-1
                    )
                    if history is None:
                        raise ValueError("missing causal response history")
                    past_norm = np.linalg.norm(history, axis=-1)
                    unloading = valid & (past_norm > clean_norm + 1 / 255)
                    if np.any(unloading):
                        local_unloading_sample_count += 1
                    residual_witness_samples += int(
                        np.count_nonzero(
                            unloading
                            & (actual_norm > clean_norm)
                            & np.any(actual != payload, axis=-1)
                        )
                    )
                    before += float(past_norm[unloading].sum())
                    after += float(
                        np.maximum(actual_norm - clean_norm, 0)[unloading].sum()
                    )
                elif phase in {ContactPhase.ONSET, ContactPhase.SUSTAINED}:
                    before += float(np.abs(current - baseline)[valid].sum())
                    after += float(
                        np.abs(actual.astype(np.float64) / 255 - baseline)[valid].sum()
                    )
    metrics = {
        "changed_pixel_fraction": changed / max(eligible, 1),
        "marker_changed_elements": float(marker_changes),
        "outside_support_changed_pixels": float(outside_changes),
        "max_reference_error_u8": float(max(errors, default=0)),
        "contact_observation_count": float(contact_samples),
    }
    dose, unit = changed / max(eligible, 1), "changed_pixel_fraction"
    if raw_scar or raw_memory:
        metrics["response_marker_changed_elements"] = float(response_marker_changes)
    if raw_rest_variant or fixed_plateau:
        metrics.update(
            response_marker_changed_elements=float(response_marker_changes),
            exact_response_mismatched_elements=float(exact_response_mismatches),
            dead_core_pixel_samples=float(dead_core_pixels),
        )
        if exact_response_mismatches:
            failures.append("FIXED_RESPONSE_IDENTITY_MISMATCH")
    if fullframe:
        metrics.update(
            marker_visible_fraction=1
            - occluded_marker_pixels / max(observed_marker_pixels, 1),
            observed_marker_pixel_samples=float(observed_marker_pixels),
            boundary_value_fraction=clipped_elements / max(3 * eligible, 1),
        )
        if area_dynamic:
            metrics.update(
                requested_minimum_area_fraction=float(
                    p["f4_area_dynamics"]["min_area_fraction"]
                ),
                requested_maximum_area_fraction=float(
                    p["f4_area_dynamics"]["max_area_fraction"]
                ),
                sampled_area_count=float(len(requested_areas)),
            )
            if requested_areas:
                for name, samples in (
                    ("sampled_requested_area_fraction", requested_areas),
                    ("sampled_rasterized_area_fraction", rasterized_areas),
                ):
                    metrics.update(
                        {
                            f"{name}_min": min(samples),
                            f"{name}_max": max(samples),
                            f"{name}_mean": float(np.mean(samples)),
                        }
                    )
        else:
            metrics["requested_occluded_area_fraction"] = float(
                p["occluded_area_fraction"]
            )
    if p.get("scar_template_version") == "ranked_band_v1":
        metrics.update(
            measured_response_support_coverage=covered_response_pixels
            / max(contact_response_pixels, 1),
            response_pixel_samples=float(contact_response_pixels),
        )
        if p.get("dynamic_profile") in {
            VISIBLE_DYNAMIC_PROFILE,
            CHALLENGE_DYNAMIC_PROFILE,
        }:
            metrics.update(
                maximum_added_mask_area_fraction=max(visible_added_areas, default=0.0),
                maximum_frame_mask_xor_fraction=max(visible_mask_changes, default=0.0),
            )
    if (
        not fullframe
        and not fixed_plateau
        and op
        in {
            "F2_spatial_sensitivity_loss",
            "F4_local_nonresponsive_patch",
            "F7_high_load_saturation",
        }
    ):
        dose = max(0.0, 1 - after / max(before, 1e-12))
        unit = "marker_excluded_optical_response_attenuation"
        if before <= 1e-8:
            failures.append("NO_CONTACT_SAMPLE")
    if not fullframe and op in {
        "F2_spatial_sensitivity_loss",
        "F4_local_nonresponsive_patch",
    }:
        metrics.update(
            local_response_pixel_samples=float(local_samples),
            core_response_pixel_samples=float(core_samples),
            core_response_projection_gain=core_projection / max(core_energy, 1e-12),
            response_floor_u8=2.0,
        )
        if not local_samples:
            failures.append("NO_LOCAL_CONTACT_RESPONSE")
    if op == "F5_contact_shape_distortion" and not contact_samples:
        failures.append("NO_CONTACT_SAMPLE")
    if op == "F7_high_load_saturation":
        metrics["above_knee_pixel_samples"] = float(above_knee_samples)
        if not above_knee_samples:
            failures.append("NO_ABOVE_KNEE_SAMPLE")
        if fixed_plateau:
            dose = plateau_samples / max(eligible, 1)
            unit = "fixed_calibration_plateau_pixel_fraction"
            metrics.update(
                fixed_plateau_pixel_samples=float(plateau_samples),
                low_response_identity_pixel_samples=float(low_response_samples),
                unsupported_preserved_pixel_samples=float(unsupported_preserved),
            )
            if not plateau_samples:
                failures.append("NO_FIXED_PLATEAU_SAMPLE")
    if op == "F6_history_residual_imprint":
        dose = after / max(before, 1 / 255)
        unit = "locally_unloaded_history_response_fraction"
        metrics.update(
            release_sample_count=float(release_count),
            local_unloading_sample_count=float(local_unloading_sample_count),
            recovery_tau_s=float(p["recovery_tau_s"]),
            residual_witness_pixel_samples=float(residual_witness_samples),
        )
        if p.get("missing_history_policy") == "causal_hold_rest_v1":
            metrics.update(
                history_imputed_pixel_samples=float(history_imputed_pixels),
                history_rest_fallback_pixel_samples=float(history_rest_pixels),
                history_hold_pixel_samples=float(history_hold_pixels),
            )
        if not local_unloading_sample_count:
            failures.append("NO_LOCAL_UNLOADING_SAMPLE")
        elif not residual_witness_samples:
            failures.append("NO_RESIDUAL_WITNESS")
        if first_f6_mismatch is not None:
            LOGGER.warning(
                "F6 optical signature mismatch: frame=%d slot=%s "
                "max_reference_error_u8=%d local_unloading_sample_count=%d "
                "residual_witness_pixel_samples=%d release_sample_count=%d",
                first_f6_mismatch[0],
                first_f6_mismatch[1],
                max(errors),
                local_unloading_sample_count,
                residual_witness_samples,
                release_count,
            )
    if marker_changes:
        failures.append("MARKER_IDENTITY_CHANGED")
    if outside_changes:
        failures.append("OUTSIDE_SUPPORT_CHANGED")
    return matched and not failures, dose, unit, metrics, tuple(failures)


def _response_reference(
    manifest: FaultManifest, slot: str, elapsed: float
) -> dict[str, Any]:
    p = manifest.parameters
    spec = p["dynamics"]
    if p.get("dynamic_profile") in {
        DYNAMIC_PROFILE,
        ENHANCED_DYNAMIC_PROFILE,
        CHALLENGE_DYNAMIC_PROFILE,
    }:

        def draw(n: int, axis: str) -> float:
            key = dict(
                namespace="robotactile.mechanism.v2",
                seed=manifest.operator_seed,
                operator=manifest.operator_id,
                slot=slot,
                event=n,
                axis=axis,
            )
            return int(canonical_hash(key)[:8], 16) / 4294967295

        cursor, event = 0.0, 0
        last = np.ones(3)
        while True:
            hold = 0.5 + 1.5 * draw(event, "dwell")
            if p.get("dynamic_profile") == CHALLENGE_DYNAMIC_PROFILE:
                preceding_high = (
                    event == 0 or (event - 1 + int(draw(0, "class") >= 0.5)) % 2
                )
                limits = spec["high_dwell_s" if preceding_high else "low_dwell_s"]
                hold = limits[0] + (limits[1] - limits[0]) * draw(event, "dwell")
            change = 0.1 + 0.3 * draw(event, "transition")
            target = (0.6 + 0.4 * draw(event, "common")) * np.asarray(
                [0.7 + 0.3 * draw(event, a) for a in ("r", "g", "b")]
            )
            if p.get("dynamic_profile") in {
                ENHANCED_DYNAMIC_PROFILE,
                CHALLENGE_DYNAMIC_PROFILE,
            }:
                high = (event + int(draw(0, "class") >= 0.5)) % 2
                width = float(spec["contrast_fraction"])

                def enhanced(
                    axis: str,
                    bounds: Sequence[float],
                    high: int = high,
                    width: float = width,
                    event: int = event,
                ) -> float:
                    position = high * (1 - width) + width * draw(event, axis)
                    return bounds[0] + (bounds[1] - bounds[0]) * position

                target = enhanced("common", spec["common_gain"]) * np.array(
                    [enhanced(axis, spec["channel_gain"]) for axis in ("r", "g", "b")]
                )
            if elapsed <= cursor + hold + change:
                t = max(0.0, min(1.0, (elapsed - cursor - hold) / change))
                t = 3 * t**2 - 2 * t**3
                return dict(
                    target_gain_rgb=np.asarray(p["target_gain_rgb"])
                    * ((1 - t) * last + t * target),
                    target_offset_rgb=np.asarray(p["target_offset_rgb"]),
                )
            cursor += hold + change
            last, event = target, event + 1
    position = elapsed / spec["correlation_s"]
    knot = int(math.floor(position))
    u = position - knot
    blend = 3 * u * u - 2 * u * u * u

    def axis_value(axis: str) -> float:
        values = []
        for number in (knot, knot + 1):
            digest = canonical_hash(
                dict(
                    namespace="robotactile.mechanism.v1",
                    seed=manifest.operator_seed,
                    operator=manifest.operator_id,
                    slot=slot,
                    axis=axis,
                    knot=number,
                )
            )
            values.append(2 * int(digest[:8], 16) / 0xFFFFFFFF - 1)
        return values[0] + blend * (values[1] - values[0])

    shared = axis_value("shared")
    driver = np.array(
        [0.8 * shared + 0.2 * axis_value(axis) for axis in ("r", "g", "b")]
    )
    scale = 1 - math.exp(-elapsed / spec["correlation_s"])
    return dict(
        target_gain_rgb=np.asarray(p["target_gain_rgb"])
        * (1 + spec["gain_fraction"] * scale * driver),
        target_offset_rgb=np.asarray(p["target_offset_rgb"])
        + spec["offset_amplitude"] * scale * driver,
    )


def _motion_reference(
    previous: dict[str, Any],
    weights: Array,
    valid: Array,
    center: Array,
    now: float,
    spec: Mapping[str, Any],
    field: Array,
) -> tuple[Array, bool]:
    """Independent scalar-coordinate bilinear translation witness on common support."""
    if now - previous["time"] > spec["motion_history_max_s"]:
        return np.zeros(2), False
    common_support = valid & previous["valid"]
    previous_rgb, current_rgb = previous["field"][common_support], field[common_support]
    if len(previous_rgb):
        stationary_explanation = True
        for channel in range(current_rgb.shape[-1]):
            design = np.column_stack(
                [previous_rgb[:, channel], np.ones(len(previous_rgb))]
            )
            coefficients = np.linalg.lstsq(design, current_rgb[:, channel], rcond=None)[
                0
            ]
            error = np.max(np.abs(design @ coefficients - current_rgb[:, channel]))
            stationary_explanation &= bool(coefficients[0] >= -1e-10 and error <= 1e-10)
        if stationary_explanation:
            return np.zeros(2), False
    h, w = weights.shape

    def scores(sample: dict[str, Any], shift: Array) -> tuple[float, float]:
        rows, columns = np.indices(weights.shape)
        u = columns - shift[0] * (w - 1)
        v = rows - shift[1] * (h - 1)
        admissible = (u >= 0) & (u < w - 1) & (v >= 0) & (v < h - 1)
        left = np.maximum(0, np.minimum(w - 2, np.floor(u).astype(int)))
        top = np.maximum(0, np.minimum(h - 2, np.floor(v).astype(int)))
        a, b = u - left, v - top
        transformed = np.zeros_like(field)
        common = admissible & valid & sample["valid"]
        for ox, oy, factor in (
            (0, 0, (1 - a) * (1 - b)),
            (1, 0, a * (1 - b)),
            (0, 1, (1 - a) * b),
            (1, 1, a * b),
        ):
            transformed += factor[..., None] * sample["field"][top + oy, left + ox]
            common &= sample["valid"][top + oy, left + ox]
        current = field[common]
        if not len(current):
            return 0.0, 0.0

        def normalized(pixels: Array) -> Array:
            centered = pixels - np.sum(pixels, axis=0) / len(pixels)
            length = np.sqrt(np.sum(centered**2, axis=0))
            return centered / np.maximum(length, 1e-12)

        current = normalized(current)

        def cosine(a: Array) -> float:
            a = normalized(a)
            return float(
                np.sum(a * current)
                / max(np.sqrt(np.sum(a * a) * np.sum(current * current)), 1e-12)
            )

        return cosine(transformed[common]), cosine(sample["field"][common])

    step = center - np.asarray(previous["centroid"])
    if np.sqrt(np.sum(step * step)) <= 1e-12:
        return np.zeros(2), False
    moved, held = scores(previous, step)
    if moved < spec["motion_similarity_min"] or moved <= held:
        return np.zeros(2), False
    continuous = bool(np.sum(step * previous.get("recent_step", step)) > 0)
    if not continuous:
        previous = dict(previous, motion_history=[])
    for candidate in [previous] + previous.get("motion_history", [])[::-1]:
        age = now - candidate["time"]
        if (
            candidate is not previous
            and not spec["motion_history_min_s"] <= age <= spec["motion_history_max_s"]
        ):
            continue
        shift = center - candidate["centroid"]
        length = np.sqrt(np.sum(shift * shift))
        if (
            not spec["motion_floor"] < length <= spec["motion_limit"]
            or np.sum(shift * step) <= 0
        ):
            continue
        moved, held = scores(candidate, shift)
        if (
            moved >= spec["motion_similarity_min"]
            and moved - held > spec["motion_similarity_improvement"]
        ):
            return shift, continuous
    return np.zeros(2), continuous


def _contact_reference(
    payload: Array,
    baseline: Array,
    phase: ContactPhase,
    now: float,
    manifest: FaultManifest,
    slot: str,
    previous: dict[str, Any],
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Replay contact equations independently; no production state updater is used."""
    p, op = manifest.parameters, manifest.operator_id
    spec = p["dynamics"]
    v4 = p.get("dynamic_profile") in {
        VISIBLE_DYNAMIC_PROFILE,
        CHALLENGE_DYNAMIC_PROFILE,
    }
    v5 = p.get("dynamic_profile") == CHALLENGE_DYNAMIC_PROFILE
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
    template = p.get("spatial_calibration", {}).get("slots", {}).get(slot)
    if op.startswith("F3_") and template is None:
        raise ValueError("F3 reference requires calibrated slot")
    anchor = (
        template["center_xy"]
        if template
        else spec.get("anchor_xy", p.get("center_xy", [0.5, 0.5]))
    )
    field, _, support = optical_field_support(payload, p["optical"])
    h, w = payload.shape[:2]
    y, x = np.indices((h, w), dtype=float)
    x, y = x / (w - 1), y / (h - 1)
    region = (x - anchor[0]) ** 2 + (y - anchor[1]) ** 2 <= spec[
        "local_proxy_radius_fraction"
    ] ** 2
    reliable = (
        np.count_nonzero(region & support) / max(1, np.count_nonzero(region))
        >= spec["minimum_support"]
    )
    energy = np.sqrt(np.sum((field - baseline) ** 2, axis=-1))
    weights = energy * np.logical_and(region & support, energy > spec["proxy_floor"])
    mass = float(weights.sum())
    available = bool(
        reliable and mass > 0 and phase in {ContactPhase.ONSET, ContactPhase.SUSTAINED}
    )
    center = np.array([np.sum(weights * x), np.sum(weights * y)]) / max(mass, 1e-12)
    target = (
        min(1.0, mass / max(1, np.count_nonzero(region)) / spec["proxy_scale"])
        if available
        else 0.0
    )
    elapsed = now - previous["time"] if previous else 0.0
    if not math.isfinite(now) or elapsed < 0:
        raise ValueError("contact reference requires finite non-decreasing source time")
    strength = previous.get("strength", 0.0)
    maturity = previous.get("contact_maturity", 0.0)
    drag = np.array(previous.get("drag", [0.0, 0.0]))
    boundary_displacement = float(previous.get("boundary_displacement", 0.0))
    tangent_offset = float(previous.get("tangent_offset", 0.0))
    direction = np.array(previous.get("direction", [1.0, 0.0]))
    has_heading = bool(previous.get("direction_initialized", False))
    recent_step = center - np.asarray(previous["centroid"]) if previous else np.zeros(2)
    history_continuous = False
    if (available or v2) and elapsed > 0:
        tau = (
            spec["state_tau_s"]
            if available
            else spec.get("release_tau_s", spec["state_tau_s"])
        )
        coefficient = 1 - math.exp(-elapsed / tau)
        strength = strength * (1 - coefficient) + target * coefficient
        if v2 and op.startswith("F5_"):
            maturity = (1 - coefficient) * maturity + coefficient * float(available)
        driven_drag = np.zeros(2)
        credible_motion = False
        if available and previous.get("available", False):
            if v3:
                delta, history_continuous = _motion_reference(
                    previous, weights, region & support, center, now, spec, field
                )
            else:
                delta = center - np.asarray(previous["centroid"])
            distance = np.sqrt(np.sum(delta**2))
            credible_motion = spec["motion_floor"] < distance <= spec["motion_limit"]
            if credible_motion and not v3:
                shift_x, shift_y = np.rint(delta * [w - 1, h - 1]).astype(int)
                past = previous["weights"]
                shifted = np.roll(past, (shift_y, shift_x), axis=(0, 1))
                denominator = max(
                    float(np.sqrt(np.sum(past**2) * np.sum(weights**2))), 1e-12
                )
                similarity = float(np.sum(shifted * weights)) / denominator
                stationary = float(np.sum(past * weights)) / denominator
                credible_motion = (
                    similarity >= spec["motion_similarity_min"]
                    and similarity > stationary + spec["motion_similarity_improvement"]
                )
            if credible_motion:
                if v2:
                    driven_drag = (
                        delta
                        / max(float(np.linalg.norm(delta)), 1e-12)
                        * float(spec.get("maximum_drag_bend_fraction", 0.075))
                    )
                else:
                    drag = np.minimum(0.015, np.maximum(-0.015, drag + delta))
                target_heading = math.atan2(delta[1], delta[0])
                if has_heading or v2:
                    heading = math.atan2(direction[1], direction[0])
                    arc = (target_heading - heading + math.pi) % (2 * math.pi) - math.pi
                    # The contract resolves an antipodal tie counterclockwise.
                    if abs(abs(arc) - math.pi) <= 1e-12:
                        arc = math.pi
                    direction_coefficient = (
                        1 - math.exp(-elapsed / spec["direction_tau_s"])
                        if v4 and op.startswith("F5_")
                        else coefficient
                    )
                    target_heading = heading + direction_coefficient * arc
                direction = np.array(
                    [math.cos(target_heading), math.sin(target_heading)]
                )
                has_heading = True
        if v2:
            drag_coefficient = (
                1 - math.exp(-elapsed / spec["release_tau_s"])
                if v3 and not credible_motion
                else coefficient
            )
            drag = drag * (1 - drag_coefficient) + drag_coefficient * driven_drag
            if v4 and op.startswith("F3_"):
                target_boundary = 0.0
                if credible_motion:
                    dominant = float(delta[int(np.argmax(np.abs(delta)))])
                    target_boundary = math.copysign(
                        float(spec["maximum_drag_bend_fraction"]), dominant
                    )
                boundary_displacement = (
                    1 - drag_coefficient
                ) * boundary_displacement + drag_coefficient * target_boundary
                if v5:
                    target_offset = 0.0
                    if credible_motion:
                        slope = float(template["slope"])
                        projection = (delta[0] + slope * delta[1]) / math.sqrt(
                            1 + slope * slope
                        )
                        target_offset = (
                            spec["maximum_tangent_offset_fraction"]
                            * projection
                            / max(float(np.linalg.norm(delta)), 1e-12)
                        )
                    tangent_decay = math.exp(
                        -elapsed
                        / spec["tangent_tau_s" if credible_motion else "release_tau_s"]
                    )
                    tangent_offset = (
                        tangent_decay * tangent_offset
                        + (1 - tangent_decay) * target_offset
                    )
    updated = (
        previous
        if previous and elapsed == 0
        else dict(
            time=now,
            strength=strength,
            contact_maturity=maturity,
            drag=drag,
            direction=direction,
            direction_initialized=has_heading,
            centroid=center,
            available=available,
            weights=weights.copy(),
        )
    )
    if v3 and (not previous or elapsed > 0):
        samples = []
        if history_continuous:
            samples = [
                sample
                for sample in previous.get("motion_history", [])
                if now - sample["time"] <= spec["motion_history_max_s"]
            ]
        if available:
            samples.append(
                dict(
                    time=now,
                    centroid=center.copy(),
                    weights=weights.copy(),
                    field=field.copy(),
                    valid=(region & support).copy(),
                )
            )
        updated.update(
            field=field.copy(),
            recent_step=recent_step.copy(),
            valid=(region & support).copy(),
            motion_history=samples[-int(spec["motion_history_max_frames"]) :],
        )
    if v4 and op.startswith("F3_") and (not previous or elapsed > 0):
        updated["boundary_displacement"] = boundary_displacement
        if v5:
            updated["tangent_offset"] = tangent_offset
    if op.startswith("F2_"):
        state = dict(
            center_xy=anchor,
            aspect=1 + 0.05 * strength,
            lobe=0.0,
            radius_scale=0.9 + 0.1 * strength,
            loss_scale=0.8 + 0.2 * strength,
        )
    elif op.startswith("F3_"):
        state = dict(
            center_xy=anchor,
            slope=template["slope"] + 0.08 * strength,
            bend=[0.02 * strength + float(drag[0]), float(drag[1])],
            width_wave=0.1 * strength,
            area_fraction=template["area_fractions"][
                (manifest.severity_level - 1) // 2
            ],
        )
    else:
        state = dict(
            center_xy=anchor,
            aspect=1.0,
            angle=math.atan2(direction[1], direction[0]),
            displacement_fraction=p["displacement_fraction"] * (0.8 + 0.2 * strength),
            support_radius_fraction=p["support_radius_fraction"],
        )
    if v2:
        if op.startswith("F2_"):
            state.update(
                aspect=1.0,
                radius_scale=1.0,
                loss_scale=1.0,
                preserve_baseline=True,
                strength=strength,
                added_area_fraction=spec["added_area_fraction"],
            )
        elif op.startswith("F3_"):
            state.update(
                slope=template["slope"],
                bend=drag.tolist(),
                width_wave=0.0,
                permanent_core=True,
                baseline_slope=template["slope"],
            )
            if "f3_intensity_variant" in p:
                state["maximum_drag_bend_fraction"] = float(
                    spec["maximum_drag_bend_fraction"]
                )
            if v4:
                state.update(
                    boundary_renderer=spec["boundary_renderer"],
                    boundary_displacement_fraction=boundary_displacement,
                    tangential_width_fraction=spec["tangential_width_fraction"],
                    maximum_added_area_fraction=spec["maximum_added_area_fraction"],
                )
                if v5:
                    state["tangent_offset_fraction"] = tangent_offset
        else:
            state["require_interior"] = True
            state["displacement_fraction"] = p["displacement_fraction"] * (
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
    return state, updated


def _dynamic_patch_radius_reference(
    shape: tuple[int, ...], state: Mapping[str, Any]
) -> Array:
    """Evaluate anchored F2 ellipses independently of production masks."""
    height, width = shape[:2]
    yy, xx = np.indices((height, width), dtype=float)
    center_x, center_y = state["center_xy"]
    aspect = float(state["aspect"])
    dx = (xx - center_x * (width - 1)) / (min(height, width) * aspect)
    dy = (yy - center_y * (height - 1)) * aspect / min(height, width)
    return np.sqrt(dx**2 + dy**2)


def _dynamic_mask_reference(
    shape: tuple[int, ...], state: Mapping[str, Any], fraction: float
) -> Array:
    height, width = shape[:2]
    if state.get("boundary_renderer") in {
        "attached_boundary_v2",
        "attached_boundary_v3",
    }:
        # Independent column-wise extrusion of the immutable core. Pixel
        # selection uses an explicit row-major tie key rather than stable sort.
        selected = ranked_spatial_mask(
            shape, tuple(state["center_xy"]), fraction, slope=state["baseline_slope"]
        )
        displacement = float(state["boundary_displacement_fraction"])
        candidates: list[tuple[float, int]] = []
        half_width = float(state["tangential_width_fraction"]) * width / 2
        for column in range(width):
            members = np.flatnonzero(selected[:, column])
            if not len(members) or displacement == 0:
                continue
            position = (
                column
                + 0.5
                - (state["center_xy"][0] + state.get("tangent_offset_fraction", 0.0))
                * width
            ) / half_width
            if abs(position) >= 1:
                continue
            depth = abs(displacement) * min(height, width) * (1 - position**2) ** 2
            edge = int(members[-1] if displacement > 0 else members[0])
            for distance in range(1, int(math.floor(depth)) + 1):
                row = edge + distance if displacement > 0 else edge - distance
                if 0 <= row < height:
                    candidates.append((distance / depth, row * width + column))
        candidates.sort()
        maximum = int(math.floor(state["maximum_added_area_fraction"] * height * width))
        for _, index in candidates[:maximum]:
            selected.ravel()[index] = True
        return selected
    yy, xx = np.indices((height, width), dtype=float)
    x = (xx + 0.5) / width - float(state["center_xy"][0])
    y = (yy + 0.5) / height - float(state["center_xy"][1])
    bend_sin, bend_cos = state["bend"]
    second_mode = np.cos(4 * np.pi * x)
    if state.get("permanent_core"):
        second_mode = np.sin(4 * np.pi * x)
        factor = (
            min(height, width)
            / height
            / max(
                1.0,
                (abs(bend_sin) + abs(bend_cos))
                / float(state.get("maximum_drag_bend_fraction", 0.075)),
            )
        )
        bend_sin, bend_cos = bend_sin * factor, bend_cos * factor
    line = (
        float(state["slope"]) * x
        + bend_sin * np.sin(2 * np.pi * x)
        + bend_cos * second_mode
    )
    distance = np.abs(y - line) / (
        1 + float(state["width_wave"]) * np.sin(2 * np.pi * x)
    )
    # Explicit row-major tie key is independent of production's stable argsort.
    order = np.lexsort((np.arange(height * width), distance.ravel()))
    selected = np.zeros(height * width, dtype=bool)
    selected[order[: round(fraction * height * width)]] = True
    selected = selected.reshape(height, width)
    if state.get("permanent_core"):
        selected |= ranked_spatial_mask(
            shape, tuple(state["center_xy"]), fraction, slope=state["baseline_slope"]
        )
    return selected


def _dynamic_warp_reference(
    payload: Array, state: Mapping[str, Any], minimum_image_side: int
) -> Array:
    """Direct 2D bilinear reference, without production warp or sampling calls."""
    height, width = payload.shape[:2]
    if min(height, width) < minimum_image_side:
        raise ValueError(
            "dynamic F5 reference requires the declared minimum image side"
        )
    yy, xx = np.indices((height, width), dtype=float)
    cx, cy = state["center_xy"]
    radius = min(height, width) * float(state["support_radius_fraction"])
    rx, ry = radius * float(state["aspect"]), radius / float(state["aspect"])
    if state.get("require_interior") and not (
        rx < min(cx * (width - 1), (1 - cx) * (width - 1))
        and ry < min(cy * (height - 1), (1 - cy) * (height - 1))
    ):
        raise ValueError("dynamic F5 reference support must be interior")
    magnitude = min(height, width) * float(state["displacement_fraction"])
    exponent = float(state.get("radial_taper_exponent", 2.0))
    gradient = 1.5 if exponent == 1.5 else 8 / (3 * math.sqrt(3))
    if (
        exponent not in (1.5, 2.0)
        or min(rx, ry) <= 0
        or gradient * abs(magnitude) / min(rx, ry) >= 1
    ):
        raise ValueError("dynamic F5 reference map can fold")
    r2 = ((xx - cx * (width - 1)) / rx) ** 2 + ((yy - cy * (height - 1)) / ry) ** 2
    weight = np.maximum(0, 1 - r2) ** exponent
    sx = xx - weight * magnitude * math.cos(float(state["angle"]))
    sy = yy - weight * magnitude * math.sin(float(state["angle"]))
    if np.any((sx < 0) | (sx > width - 1) | (sy < 0) | (sy > height - 1)):
        raise ValueError("dynamic F5 reference map leaves source frame")
    x0, y0 = np.floor(sx).astype(int), np.floor(sy).astype(int)
    x1, y1 = np.minimum(width - 1, x0 + 1), np.minimum(height - 1, y0 + 1)
    fx, fy = (sx - x0)[..., None], (sy - y0)[..., None]
    return (
        (1 - fx) * (1 - fy) * payload[y0, x0]
        + fx * (1 - fy) * payload[y0, x1]
        + (1 - fx) * fy * payload[y1, x0]
        + fx * fy * payload[y1, x1]
    )


def _warp_reference(payload: Array, manifest: FaultManifest) -> Array:
    height, width = payload.shape[:2]
    yy, xx = np.mgrid[:height, :width]
    cx, cy = (float(v) for v in manifest.parameters["center_xy"])
    radius = min(height, width) * float(manifest.parameters["support_radius_fraction"])
    r2 = ((xx - cx * (width - 1)) ** 2 + (yy - cy * (height - 1)) ** 2) / radius**2
    weight = np.maximum(1 - r2, 0) ** 2
    source_x = xx - weight * float(manifest.parameters["displacement_fraction"]) * min(
        height, width
    )
    output = payload.astype(np.float64).copy()
    for y in range(height):
        for channel in range(3):
            output[y, :, channel] = np.interp(
                source_x[y], np.arange(width), payload[y, :, channel]
            )
    return output
