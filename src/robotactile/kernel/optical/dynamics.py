"""Mechanism-driven optical engineering hypotheses; not calibrated force models."""

from __future__ import annotations

import math
from collections.abc import Mapping
from typing import TYPE_CHECKING, Any

import numpy as np

from robotactile.kernel.contracts import Array, canonical_hash

if TYPE_CHECKING:
    from robotactile.kernel.manifests import FaultManifest

LEGACY_DYNAMIC_PROFILE = "mechanism_driven_v1"
DYNAMIC_PROFILE = "mechanism_driven_v2"
ENHANCED_DYNAMIC_PROFILE = "mechanism_driven_v3"
VISIBLE_DYNAMIC_PROFILE = "mechanism_driven_v4"
CHALLENGE_DYNAMIC_PROFILE = "mechanism_driven_v5"
SUPPORTED_DYNAMIC_PROFILES = frozenset(
    {
        LEGACY_DYNAMIC_PROFILE,
        DYNAMIC_PROFILE,
        ENHANCED_DYNAMIC_PROFILE,
        VISIBLE_DYNAMIC_PROFILE,
        CHALLENGE_DYNAMIC_PROFILE,
    }
)
DYNAMIC_OPERATORS = frozenset(
    {
        "F1_global_response_drift",
        "F2_spatial_sensitivity_loss",
        "F3_persistent_surface_artifact",
        "F5_contact_shape_distortion",
        "F6_history_residual_imprint",
    }
)


def smooth_value(
    seed: int, operator: str, slot: str, axis: str, position: float
) -> float:
    if not math.isfinite(position) or position < 0:
        raise ValueError("dynamic position must be finite and non-negative")
    knot = math.floor(position)
    fraction = position - knot
    blend = fraction * fraction * (3 - 2 * fraction)

    def value(number: int) -> float:
        digest = canonical_hash(
            dict(
                namespace="robotactile.mechanism.v1",
                seed=seed,
                operator=operator,
                slot=slot,
                axis=axis,
                knot=number,
            )
        )
        return 2 * int(digest[:8], 16) / 0xFFFFFFFF - 1

    return (1 - blend) * value(knot) + blend * value(knot + 1)


def extend_dynamic_parameters(
    operator: str,
    seed: int,
    start: int,
    stop: int,
    supplied: Mapping[str, Any],
    base: dict[str, Any],
) -> dict[str, Any]:
    variant = supplied.get("f3_intensity_variant")
    if "f3_intensity_variant" in supplied and (
        (variant, supplied.get("dynamic_profile"))
        not in {
            ("pronounced_boundary_v1", ENHANCED_DYNAMIC_PROFILE),
            ("attached_boundary_v2", VISIBLE_DYNAMIC_PROFILE),
            ("attached_boundary_v3", CHALLENGE_DYNAMIC_PROFILE),
        }
        or operator != "F3_persistent_surface_artifact"
    ):
        raise ValueError("unsupported F3 intensity variant/profile/operator")
    if "dynamic_profile" not in supplied:
        return base
    if (
        supplied["dynamic_profile"] not in SUPPORTED_DYNAMIC_PROFILES
        or operator not in DYNAMIC_OPERATORS
    ):
        raise ValueError("unsupported dynamic_profile/operator combination")
    if supplied["dynamic_profile"] == VISIBLE_DYNAMIC_PROFILE and (
        operator
        not in {"F3_persistent_surface_artifact", "F5_contact_shape_distortion"}
        or (operator.startswith("F3_") and variant != "attached_boundary_v2")
    ):
        raise ValueError("visible dynamics require F3 attached_boundary_v2 or F5")
    if (
        supplied["dynamic_profile"] == CHALLENGE_DYNAMIC_PROFILE
        and operator.startswith("F3_")
        and variant != "attached_boundary_v3"
    ):
        raise ValueError("challenge F3 requires attached_boundary_v3")
    if (
        "sample_period_s" not in base
        or base.get("marker_policy") == "occlude_including_markers_v1"
    ):
        raise ValueError(
            "mechanism dynamics require a marker-preserving optical registry"
        )
    spec: dict[str, Any] = dict(
        clock="source_elapsed_seconds",
        state_tau_s=0.4,
        proxy_floor=2 / 255,
        proxy_scale=0.15,
        minimum_support=0.95,
        motion_limit=0.08,
        motion_floor=0.0005,
        local_proxy_radius_fraction=min(
            0.25, float(base.get("support_radius_fraction", 0.25))
        ),
        motion_similarity_min=0.98,
        motion_similarity_improvement=0.0001,
        initialization="rest_zero_state",
        reset="new_episode_instance",
        missing_driver="hold_state_no_motion",
        slot_coupling="independent_clean_contact",
        evidence_tier="engineering_hypothesis_not_hardware_calibrated",
    )
    if operator.startswith("F1_"):
        spec.update(
            correlation_s=8.0,
            gain_fraction=0.05,
            offset_amplitude=0.005,
            channel_coupling=0.8,
            trajectory="seeded_cubic_hash_knots_v1",
        )
    elif operator.startswith("F2_"):
        if not 0 < float(base["retained_gain"]) < 1:
            raise ValueError(
                "dynamic F2 requires partial retained gain strictly between zero and one"
            )
        spec.update(minimum_loss_scale=0.8, minimum_radius_scale=0.9, aspect_limit=1.05)
    elif operator.startswith("F3_"):
        if base.get("scar_template_version") != "ranked_band_v1" or not base.get(
            "spatial_calibration", {}
        ).get("slots"):
            raise ValueError(
                "dynamic F3 requires ranked contact-scar spatial calibration"
            )
        spec.update(
            maximum_drag_bend_fraction=0.015,
            slope_amplitude=0.08,
            bend_fraction=0.02,
            width_wave_amplitude=0.1,
            area_policy="preserve_calibration_pixel_count",
        )
    elif operator.startswith("F5_"):
        radius = float(base["support_radius_fraction"])
        if radius <= 0 or radius * 48 / 47 >= 0.5:
            raise ValueError(
                "dynamic F5 support must be strictly interior at minimum side 48"
            )
        if (
            8 * abs(float(base["displacement_fraction"])) / (3 * math.sqrt(3) * radius)
            >= 1
        ):
            raise ValueError("dynamic F5 full displacement envelope can fold")
        spec.update(
            minimum_image_side=48,
            displacement_scale_min=0.8,
            anchor_xy=[0.5, 0.5],
            boundary_policy="fixed_interior_circle_v1",
        )
    else:
        spec.update(coefficients="fixed_manifest_mix_and_time_constants")
    if supplied["dynamic_profile"] in {
        DYNAMIC_PROFILE,
        ENHANCED_DYNAMIC_PROFILE,
        VISIBLE_DYNAMIC_PROFILE,
        CHALLENGE_DYNAMIC_PROFILE,
    }:
        spec.update(
            evidence_tier="rgb_optical_surrogate_not_physical_renderer",
            missing_driver="release_to_baseline_no_motion",
        )
        if operator.startswith("F1_"):
            for key in (
                "correlation_s",
                "gain_fraction",
                "offset_amplitude",
                "channel_coupling",
            ):
                spec.pop(key)
            spec.update(
                trajectory="seeded_dwell_transition_v2",
                dwell_s=[0.5, 2.0],
                transition_s=[0.1, 0.4],
                common_gain=[0.6, 1.0],
                channel_gain=[0.7, 1.0],
                offset_policy="fixed_baseline",
            )
        elif operator.startswith("F2_"):
            spec.update(
                minimum_loss_scale=1.0,
                minimum_radius_scale=1.0,
                aspect_limit=1.0,
                added_area_fraction=0.25,
                state_tau_s=0.25,
                release_tau_s=1.0,
                baseline_policy="exact_original_support_plus_disjoint_outer_ring",
                fringe_profile="sin_squared_zero_at_both_edges",
            )
        elif operator.startswith("F3_"):
            spec.update(
                maximum_drag_bend_fraction=0.075,
                state_tau_s=0.4,
                release_tau_s=0.4,
                slope_amplitude=0.0,
                bend_fraction=0.0,
                width_wave_amplitude=0.0,
                area_policy="permanent_core_union_reversible_attached_boundary",
                mechanism="membrane_coating_local_delamination",
            )
        elif operator.startswith("F5_"):
            radius = float(base["support_radius_fraction"])
            if (
                8
                * 1.1
                * abs(float(base["displacement_fraction"]))
                / (3 * math.sqrt(3) * radius)
                >= 1
            ):
                raise ValueError("dynamic F5 full v2 displacement envelope can fold")
            spec.update(
                state_tau_s=0.2,
                release_tau_s=0.2,
                displacement_scale_min=0.0,
                displacement_scale_max=1.1,
                contact_gate="independent_causal_contact_maturity",
                maturity_target="one_for_credible_contact_zero_otherwise",
                mature_peak_scale="one_plus_0.1_bounded_local_load",
                direction_tau_s=0.2,
            )
        else:
            spec.update(
                slow_recovery_tau_s=20.0,
                slow_history_fraction=0.35,
                coefficients="baseline_fast_plus_slow_residual_branch",
            )
    if supplied["dynamic_profile"] in {
        ENHANCED_DYNAMIC_PROFILE,
        VISIBLE_DYNAMIC_PROFILE,
        CHALLENGE_DYNAMIC_PROFILE,
    }:
        if operator.startswith("F1_"):
            spec.update(
                trajectory="seeded_alternating_dwell_transition_v3",
                contrast_fraction=0.2,
            )
        elif operator.startswith("F2_"):
            spec.update(added_area_fraction=0.4)
        elif operator.startswith("F3_"):
            spec.update(state_tau_s=0.2)
        elif operator.startswith("F5_"):
            radius = float(base["support_radius_fraction"])
            if (
                8
                * 1.15
                * abs(float(base["displacement_fraction"]))
                / (3 * math.sqrt(3) * radius)
                >= 1
            ):
                raise ValueError("dynamic F5 full v3 displacement envelope can fold")
            spec.update(
                displacement_scale_max=1.15,
                mature_peak_gain_fraction=0.15,
                mature_peak_scale="one_plus_0.15_bounded_local_load",
            )
        if operator.startswith(("F2_", "F3_", "F5_")):
            spec.update(
                motion_history_min_s=0.1,
                motion_history_max_s=0.25,
                motion_history_max_frames=32,
                motion_match="subpixel_common_support_v1",
            )
    result = dict(base, dynamic_profile=supplied["dynamic_profile"], dynamics=spec)
    if variant == "pronounced_boundary_v1":
        # Explicit new dose realization: never rewrite an existing v3 manifest.
        spec.update(
            maximum_drag_bend_fraction=0.18,
            state_tau_s=0.12,
            release_tau_s=0.6,
        )
        result["f3_intensity_variant"] = variant
    if supplied["dynamic_profile"] in {
        VISIBLE_DYNAMIC_PROFILE,
        CHALLENGE_DYNAMIC_PROFILE,
    }:
        if operator.startswith("F3_"):
            spec.update(
                maximum_drag_bend_fraction=0.22,
                state_tau_s=0.08,
                release_tau_s=0.90,
                boundary_renderer="attached_boundary_v2",
                boundary_direction_policy="signed_dominant_motion_relaxation_v1",
                tangential_width_fraction=0.50,
                maximum_added_area_fraction=0.10,
                area_policy="permanent_core_union_outward_attached_lobe",
            )
            result["f3_intensity_variant"] = variant
        elif operator.startswith("F5_"):
            radius = float(base["support_radius_fraction"])
            if (
                8
                * 1.35
                * abs(float(base["displacement_fraction"]))
                / (3 * math.sqrt(3) * radius)
                >= 1
            ):
                raise ValueError("dynamic F5 full v4 displacement envelope can fold")
            spec.update(
                state_tau_s=0.12,
                direction_tau_s=0.12,
                release_tau_s=0.40,
                displacement_scale_max=1.35,
                mature_peak_gain_fraction=0.35,
                mature_peak_scale="one_plus_0.35_bounded_local_load",
            )
    if supplied["dynamic_profile"] == CHALLENGE_DYNAMIC_PROFILE:
        if operator.startswith("F1_"):
            spec.update(
                trajectory="seeded_asymmetric_dwell_transition_v5",
                low_dwell_s=[2.0, 4.0],
                high_dwell_s=[0.5, 1.0],
            )
        elif operator.startswith("F2_"):
            spec.update(added_area_fraction=0.50, state_tau_s=0.20, release_tau_s=1.25)
        elif operator.startswith("F3_"):
            spec.update(
                boundary_renderer="attached_boundary_v3",
                tangential_width_fraction=0.65,
                maximum_tangent_offset_fraction=0.08,
                tangent_tau_s=0.60,
                motion_history_min_s=0.10,
                motion_history_max_s=0.80,
                motion_history_max_frames=128,
            )
        elif operator.startswith("F5_"):
            # (1-r²)^1.5 has max radial derivative 1.5; wider than the
            # old squared taper, with a tighter analytic no-fold bound.
            spec.update(
                release_tau_s=0.60, radial_taper_exponent=1.5, radial_gradient_bound=1.5
            )
        else:
            result["buildup_tau_s"] = 0.075
    return result


def realization(manifest: FaultManifest, slot: str, elapsed_s: float) -> dict[str, Any]:
    p = manifest.parameters
    if manifest.operator_id.startswith("F6_"):
        state = {
            key: float(p[key])
            for key in ("history_mix", "buildup_tau_s", "recovery_tau_s")
        }
        if p.get("dynamic_profile") in {
            DYNAMIC_PROFILE,
            ENHANCED_DYNAMIC_PROFILE,
            CHALLENGE_DYNAMIC_PROFILE,
        }:
            state.update(
                {
                    key: float(p["dynamics"][key])
                    for key in ("slow_recovery_tau_s", "slow_history_fraction")
                }
            )
        return state
    if not manifest.operator_id.startswith("F1_"):
        raise ValueError("contact mechanism requires clean RGB/rest history")
    spec = p["dynamics"]
    if p.get("dynamic_profile") in {
        DYNAMIC_PROFILE,
        ENHANCED_DYNAMIC_PROFILE,
        CHALLENGE_DYNAMIC_PROFILE,
    }:

        def unit(event: int, axis: str) -> float:
            digest = canonical_hash(
                dict(
                    namespace="robotactile.mechanism.v2",
                    seed=manifest.operator_seed,
                    operator=manifest.operator_id,
                    slot=slot,
                    event=event,
                    axis=axis,
                )
            )
            return int(digest[:8], 16) / 0xFFFFFFFF

        def gains(event: int) -> Array:
            if p.get("dynamic_profile") in {
                ENHANCED_DYNAMIC_PROFILE,
                CHALLENGE_DYNAMIC_PROFILE,
            }:
                high = (event + int(unit(0, "class") >= 0.5)) % 2
                fraction = float(spec["contrast_fraction"])
                lower = 1 - fraction if high else 0.0
                common = 0.6 + 0.4 * (lower + fraction * unit(event, "common"))
                return common * np.array(
                    [
                        0.7 + 0.3 * (lower + fraction * unit(event, axis))
                        for axis in ("r", "g", "b")
                    ]
                )
            common = 0.6 + 0.4 * unit(event, "common")
            return common * np.array(
                [0.7 + 0.3 * unit(event, axis) for axis in ("r", "g", "b")]
            )

        event, remaining = 0, elapsed_s
        previous = np.ones(3)
        while True:
            dwell = 0.5 + 1.5 * unit(event, "dwell")
            if p.get("dynamic_profile") == CHALLENGE_DYNAMIC_PROFILE:
                # The hold belongs to the preceding target (initial unity is high).
                high = event == 0 or (event - 1 + int(unit(0, "class") >= 0.5)) % 2
                lo, hi = spec["high_dwell_s" if high else "low_dwell_s"]
                dwell = lo + (hi - lo) * unit(event, "dwell")
            transition = 0.1 + 0.3 * unit(event, "transition")
            if remaining <= dwell + transition:
                u = min(1.0, max(0.0, (remaining - dwell) / transition))
                blend = u * u * (3 - 2 * u)
                multiplier = previous * (1 - blend) + gains(event) * blend
                return dict(
                    target_gain_rgb=(
                        np.asarray(p["target_gain_rgb"]) * multiplier
                    ).tolist(),
                    target_offset_rgb=list(p["target_offset_rgb"]),
                )
            remaining -= dwell + transition
            previous = gains(event)
            event += 1
    position = elapsed_s / float(spec["correlation_s"])
    shared = smooth_value(
        manifest.operator_seed, manifest.operator_id, slot, "shared", position
    )
    coupled = np.array(
        [
            0.8 * shared
            + 0.2
            * smooth_value(
                manifest.operator_seed, manifest.operator_id, slot, axis, position
            )
            for axis in ("r", "g", "b")
        ]
    )
    envelope = 1 - math.exp(-elapsed_s / float(spec["correlation_s"]))
    return dict(
        target_gain_rgb=(
            np.asarray(p["target_gain_rgb"])
            * (1 + float(spec["gain_fraction"]) * envelope * coupled)
        ).tolist(),
        target_offset_rgb=(
            np.asarray(p["target_offset_rgb"])
            + float(spec["offset_amplitude"]) * envelope * coupled
        ).tolist(),
    )


def dynamic_surface_mask(
    shape: tuple[int, ...], state: Mapping[str, Any], fraction: float
) -> Array:
    """V1 preserves band area; v2 unions a permanent coating core with a
    reversibly bent boundary, so actual area and contact overlap may increase.
    """
    height, width = shape[:2]
    if state.get("boundary_renderer") in {
        "attached_boundary_v2",
        "attached_boundary_v3",
    }:
        return attached_boundary_mask(shape, state, fraction)
    yy, xx = np.mgrid[:height, :width]
    cx, cy = state["center_xy"]
    x, y = (xx + 0.5) / width - cx, (yy + 0.5) / height - cy
    a, b = state["bend"]
    second = (
        np.sin(4 * np.pi * x) if state.get("permanent_core") else np.cos(4 * np.pi * x)
    )
    if state.get("permanent_core"):
        # Normalize the two modes so their combined displacement stays in the
        # declared short-side envelope; both are pinned at the attachment.
        envelope = float(state.get("maximum_drag_bend_fraction", 0.075))
        norm = max(1.0, (abs(a) + abs(b)) / envelope)
        a, b = (
            a / norm * min(height, width) / height,
            b / norm * min(height, width) / height,
        )
    centerline = state["slope"] * x + a * np.sin(2 * np.pi * x) + b * second
    score = np.abs(y - centerline) / (1 + state["width_wave"] * np.sin(2 * np.pi * x))
    order = np.argsort(score.ravel(), kind="stable")
    mask = np.zeros(height * width, dtype=bool)
    mask[order[: int(round(fraction * height * width))]] = True
    mask = mask.reshape(height, width)
    if state.get("permanent_core"):
        from robotactile.kernel.optical.stress_templates import ranked_spatial_mask

        core = ranked_spatial_mask(
            shape,
            tuple(state["center_xy"]),
            fraction,
            slope=float(state["baseline_slope"]),
        )
        mask |= core
    return mask


def attached_boundary_mask(
    shape: tuple[int, ...], state: Mapping[str, Any], fraction: float
) -> Array:
    """Outward compact lobe attached to the rasterized, immutable calibrated core.

    The continuous signed boundary state selects the edge and protrusion depth. No
    contact coverage is fitted online and no detached island can be introduced.
    """
    from robotactile.kernel.optical.stress_templates import ranked_spatial_mask

    height, width = shape[:2]
    core = ranked_spatial_mask(
        shape, tuple(state["center_xy"]), fraction, slope=float(state["baseline_slope"])
    )
    displacement = float(state["boundary_displacement_fraction"])
    envelope = float(state["maximum_drag_bend_fraction"])
    span = float(state["tangential_width_fraction"])
    cap = float(state["maximum_added_area_fraction"])
    if not all(math.isfinite(v) for v in (displacement, envelope, span, cap)) or not (
        envelope > 0
        and abs(displacement) <= envelope + 1e-12
        and 0 < span <= 1
        and 0 <= cap <= 1
    ):
        raise ValueError("invalid attached boundary envelope")
    if displacement == 0 or cap == 0:
        return core
    rows, columns = np.indices((height, width))
    offset = float(state.get("tangent_offset_fraction", 0.0))
    if not math.isfinite(offset) or abs(offset) > 0.08 + 1e-12:
        raise ValueError("invalid attached boundary tangent offset")
    coordinate = ((columns + 0.5) / width - float(state["center_xy"][0]) - offset) / (
        span / 2
    )
    profile = np.maximum(1 - coordinate**2, 0) ** 2
    has_core = np.any(core, axis=0)
    edge = (
        height - 1 - np.argmax(core[::-1], axis=0)
        if displacement > 0
        else np.argmax(core, axis=0)
    )
    distance = rows - edge if displacement > 0 else edge - rows
    depth = abs(displacement) * min(height, width) * profile
    score = np.divide(distance, depth, out=np.full_like(depth, np.inf), where=depth > 0)
    candidate = has_core & ~core & (distance > 0) & (score <= 1)
    indices = np.flatnonzero(candidate)
    maximum = int(math.floor(cap * height * width))
    if len(indices) > maximum:
        indices = indices[np.argsort(score.ravel()[indices], kind="stable")[:maximum]]
    result = core.copy()
    result.ravel()[indices] = True
    return result


def patch_radius(shape: tuple[int, ...], state: Mapping[str, Any]) -> Array:
    height, width = shape[:2]
    yy, xx = np.mgrid[:height, :width]
    cx, cy = state["center_xy"]
    x = (xx - cx * (width - 1)) / min(height, width) / state["aspect"]
    y = (yy - cy * (height - 1)) / min(height, width) * state["aspect"]
    return np.hypot(x, y)


def dynamic_patch_weight(
    shape: tuple[int, ...], p: Mapping[str, Any], state: Mapping[str, Any]
) -> Array:
    if state.get("preserve_baseline"):
        from robotactile.kernel.optical.fields import spatial_weight

        baseline = spatial_weight(shape, p, dead_patch=False)
        radius = patch_radius(shape, state)
        support = float(p["support_radius_fraction"])
        expanded = support * math.sqrt(1 + float(state["added_area_fraction"]))
        width = max(expanded - support, 1e-12)
        phase = (radius - support) / width
        fringe = np.where((phase > 0) & (phase < 1), np.sin(np.pi * phase) ** 2, 0.0)
        return baseline + float(state["strength"]) * fringe
    radius = patch_radius(shape, state)
    # Expansion stays inside the base circular support even at maximum aspect.
    scale = float(state["radius_scale"]) / float(state["aspect"])
    core = float(p["core_radius_fraction"]) * scale
    support = float(p["support_radius_fraction"]) * scale
    phase = np.clip((radius - core) / (support - core), 0, 1)
    return 0.5 * (1 + np.cos(np.pi * phase))


def dynamic_contact_warp(payload: Array, state: Mapping[str, Any]) -> Array:
    """Fold-free current-frame 2D compact displacement, no history cloning."""
    height, width = payload.shape[:2]
    if min(height, width) < int(state["minimum_image_side"]):
        raise ValueError("dynamic F5 image is below its declared minimum side")
    yy, xx = np.mgrid[:height, :width].astype(np.float64)
    cx, cy = state["center_xy"]
    radius = min(height, width) * state["support_radius_fraction"]
    rx, ry = radius * state["aspect"], radius / state["aspect"]
    if state.get("require_interior") and (
        rx >= min(cx, 1 - cx) * (width - 1) or ry >= min(cy, 1 - cy) * (height - 1)
    ):
        raise ValueError("dynamic F5 support must be strictly interior")
    displacement = min(height, width) * state["displacement_fraction"]
    exponent = float(state.get("radial_taper_exponent", 2.0))
    gradient_bound = 1.5 if exponent == 1.5 else 8 / (3 * math.sqrt(3))
    if min(rx, ry) <= 0 or gradient_bound * abs(displacement) / min(rx, ry) >= 1:
        raise ValueError("dynamic F5 displacement can fold")
    r2 = ((xx - cx * (width - 1)) / rx) ** 2 + ((yy - cy * (height - 1)) / ry) ** 2
    if exponent not in (1.5, 2.0) or (
        exponent == 1.5 and state.get("radial_gradient_bound") != 1.5
    ):
        raise ValueError("unsupported dynamic radial taper")
    weight = np.maximum(1 - r2, 0) ** exponent
    sx = xx - displacement * math.cos(state["angle"]) * weight
    sy = yy - displacement * math.sin(state["angle"]) * weight
    if np.any((sx < 0) | (sx > width - 1) | (sy < 0) | (sy > height - 1)):
        raise ValueError("dynamic F5 source map leaves current RGB frame")
    x0, y0 = np.floor(sx).astype(int), np.floor(sy).astype(int)
    x1, y1 = np.minimum(x0 + 1, width - 1), np.minimum(y0 + 1, height - 1)
    fx, fy = (sx - x0)[..., None], (sy - y0)[..., None]
    top = (1 - fx) * payload[y0, x0] + fx * payload[y0, x1]
    bottom = (1 - fx) * payload[y1, x0] + fx * payload[y1, x1]
    result = np.rint((1 - fy) * top + fy * bottom).astype(np.uint8)
    result[weight == 0] = payload[weight == 0]
    return result
