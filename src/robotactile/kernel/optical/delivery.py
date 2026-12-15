"""Production optical delivery shared by online and recorded evaluation."""

from __future__ import annotations

import math
from copy import deepcopy
from dataclasses import replace
from typing import cast

import numpy as np

from robotactile.kernel.contracts import Array, ContactPhase, EvaluationRecord
from robotactile.kernel.manifests import FaultManifest
from robotactile.kernel.operators.base import (
    baseline_for,
    fault_declared_validity,
    mark_provenance,
    replace_delivery,
)
from robotactile.kernel.operators.fidelity_transforms import compact_horizontal_warp
from robotactile.kernel.optical.contact_dynamics import ContactDynamics
from robotactile.kernel.optical.dynamics import (
    CHALLENGE_DYNAMIC_PROFILE,
    DYNAMIC_PROFILE,
    ENHANCED_DYNAMIC_PROFILE,
    VISIBLE_DYNAMIC_PROFILE,
    dynamic_contact_warp,
    dynamic_patch_weight,
    dynamic_surface_mask,
    realization,
)
from robotactile.kernel.optical.f4_area import requested_area
from robotactile.kernel.optical.fields import (
    OpticalHistorySupportError,
    optical_field,
    optical_field_support,
    restore_current_markers,
    spatial_weight,
)
from robotactile.kernel.optical.stress_templates import ranked_spatial_mask
from robotactile.kernel.rest_references import RestReferenceBundle


class OpticalDelivery:
    """One causal state per episode; no borrowed contact images or future samples."""

    def __init__(
        self, manifest: FaultManifest, rest: RestReferenceBundle | None
    ) -> None:
        self.manifest = manifest
        self.rest = rest
        self._baselines: dict[str, Array] = {}
        self._memory: dict[str, tuple[float, Array]] = {}
        self._memory_support: dict[str, Array] = {}
        self._slow_memory: dict[str, Array] = {}
        self._last_valid_field: dict[str, Array] = {}
        self._time_origins: dict[str, float] = {}
        self._last_dynamic_time: dict[str, float] = {}
        self._contact_dynamics = ContactDynamics()
        self._diagnostics: dict[str, dict] = {}
        self._ramp_end_times: dict[str, float] = {}

    @property
    def last_diagnostics(self) -> dict[str, dict]:
        """Detached audit-only values; never included in policy observations."""
        return deepcopy(self._diagnostics)

    def _baseline(self, slot: str) -> Array:
        if slot not in self._baselines:
            payload = baseline_for(slot, self.manifest, self.rest)
            if self.manifest.parameters.get("response_variant") == "memory_raw_rest_residual_v2":
                self._baselines[slot] = payload.astype(np.float64) / 255
                return self._baselines[slot]
            self._baselines[slot] = optical_field(
                payload, self.manifest.parameters["optical"]
            )[0]
        return self._baselines[slot]

    def deliver(self, record: EvaluationRecord) -> EvaluationRecord:
        manifest = self.manifest
        op = manifest.operator_id
        index = record.observation.step_index
        self._diagnostics = {}
        area_dynamic = "f4_area_profile" in manifest.parameters
        if "dynamic_profile" in manifest.parameters or area_dynamic:
            for slot in manifest.sensor_slots:
                source_time = record.provenance_for(slot).source_time_s
                if source_time is None or not math.isfinite(source_time):
                    raise ValueError(
                        "dynamic fidelity requires finite source timestamps"
                    )
                if source_time < self._last_dynamic_time.get(slot, source_time):
                    raise ValueError(
                        "dynamic fidelity source time must not go backwards"
                    )
                if not area_dynamic or manifest.active(index):
                    self._time_origins.setdefault(slot, float(source_time))
                self._last_dynamic_time[slot] = float(source_time)
        if op != "F6_history_residual_imprint" and not manifest.active(index):
            return record
        output = record
        for slot in manifest.sensor_slots:
            if op in {
                "F5_contact_shape_distortion",
                "F7_high_load_saturation",
            } and record.provenance_for(slot).phase not in {
                ContactPhase.ONSET,
                ContactPhase.SUSTAINED,
            }:
                if op.startswith("F5_") and "dynamic_profile" in manifest.parameters:
                    clean_payload = record.observation.sensor(slot).payload
                    if clean_payload is None:
                        raise ValueError(
                            "contact dynamics require a present clean frame"
                        )
                    clean_field, _, support = optical_field_support(
                        clean_payload, manifest.parameters["optical"]
                    )
                    _, self._diagnostics[slot] = self._contact_dynamics.update(
                        manifest,
                        slot,
                        clean_field,
                        self._baseline(slot),
                        support,
                        record.provenance_for(slot).phase,
                        float(record.provenance_for(slot).source_time_s),
                    )
                continue
            sensor = record.observation.sensor(slot)
            if sensor.payload is None:
                raise ValueError("optical fidelity requires a present clean frame")
            time_s = record.provenance_for(slot).source_time_s
            if time_s is None:
                raise ValueError(
                    "optical fidelity requires an authentic source timestamp"
                )
            transformed = self._transform(
                sensor.payload,
                slot,
                index,
                float(time_s),
                record.provenance_for(slot).phase,
            )
            if not manifest.active(index):
                continue
            replacement = replace(
                sensor,
                payload=transformed,
                payload_present=True,
                declared_validity=fault_declared_validity(sensor, manifest),
            )
            output = replace_delivery(
                output,
                replacement,
                mark_provenance(record.provenance_for(slot), manifest, transformed),
            )
        return output

    def _transform(
        self,
        payload: Array,
        slot: str,
        index: int,
        time_s: float,
        phase: ContactPhase = ContactPhase.SUSTAINED,
    ) -> Array:
        p = self.manifest.parameters
        op = self.manifest.operator_id
        dynamic = None
        if "dynamic_profile" in p:
            if op.startswith(("F2_", "F3_", "F5_")):
                clean_field, _, support = optical_field_support(payload, p["optical"])
                dynamic, self._diagnostics[slot] = self._contact_dynamics.update(
                    self.manifest,
                    slot,
                    clean_field,
                    self._baseline(slot),
                    support,
                    phase,
                    time_s,
                )
            elif op.startswith("F6_"):
                dynamic = realization(self.manifest, slot, 0.0)
        current = payload.astype(np.float64) / 255.0
        if p.get("response_variant") == "dead_core_raw_rest_v1":
            raw_rest = baseline_for(slot, self.manifest, self.rest)
            original_weight = spatial_weight(payload.shape, p, dead_patch=False)
            weight = (
                dynamic_patch_weight(payload.shape, p, dynamic)
                if dynamic is not None
                else original_weight
            )
            retained = float(p["peripheral_retained_gain"])
            loss = (1 - retained) * weight + retained * original_weight
            result = np.rint(
                raw_rest.astype(np.float64)
                + (1 - loss[..., None]) * (payload.astype(np.float64) - raw_rest)
            ).astype(np.uint8)
            result[original_weight == 1] = raw_rest[original_weight == 1]
            result[weight == 0] = payload[weight == 0]
            self._diagnostics.setdefault(slot, {}).update(
                response_variant=p["response_variant"],
                dead_core_pixels=int(np.count_nonzero(original_weight == 1)),
                outer_affected_pixels=int(np.count_nonzero((weight > 0) & (original_weight < 1))),
                raw_rest_core_exact=bool(np.array_equal(result[original_weight == 1], raw_rest[original_weight == 1])),
            )
            return result
        if p.get("response_variant") == "baseline_fixed_plateau_v1":
            field, _, supported = optical_field_support(payload, p["optical"])
            raw_rest = (
                baseline_for(slot, self.manifest, self.rest).astype(np.float64) / 255
            )
            magnitude = np.linalg.norm(field - self._baseline(slot), axis=-1)
            u = np.where(
                supported,
                np.clip(
                    (magnitude - float(p["response_knee"]))
                    / float(p["response_transition_width"]),
                    0,
                    1,
                ),
                0,
            )
            blend = u * u * (3 - 2 * u)
            plateau = raw_rest + float(p["plateau_headroom_fraction"]) * (1 - raw_rest)
            result = np.rint(
                np.clip(
                    current * (1 - blend[..., None]) + plateau * blend[..., None], 0, 1
                )
                * 255
            ).astype(np.uint8)
            result[blend == 0] = payload[blend == 0]
            self._diagnostics[slot] = dict(
                fixed_plateau_pixels=int(np.count_nonzero(u == 1)),
                low_response_pixels=int(np.count_nonzero(u == 0)),
                unsupported_preserved_pixels=int(np.count_nonzero(~supported)),
                evidence_tier=p["plateau_evidence"],
            )
            return result
        if p.get("marker_policy") == "occlude_including_markers_v1":
            area = float(p["occluded_area_fraction"])
            if "f4_area_profile" in p:
                elapsed = time_s - self._time_origins[slot]
                area = requested_area(
                    self.manifest.operator_seed,
                    slot,
                    elapsed,
                    profile=p["f4_area_profile"],
                )
            mask = ranked_spatial_mask(payload.shape, tuple(p["center_xy"]), area)
            if "f4_area_profile" in p:
                self._diagnostics[slot] = dict(
                    requested_area_fraction=area,
                    actual_area_fraction=float(np.mean(mask)),
                    mask_pixels=int(np.count_nonzero(mask)),
                    source_elapsed_s=elapsed,
                    source_time_s=time_s,
                )
            result = payload.copy()
            result[mask] = np.asarray(p["fill_rgb"], dtype=payload.dtype)
            return result
        if op == "F1_global_response_drift":
            progress = (index - self.manifest.start_index + 1) / (
                int(
                    p.get(
                        "rise_duration_frames",
                        self.manifest.stop_index - self.manifest.start_index,
                    )
                )
            )
            progress = min(1.0, progress)
            if "dynamic_profile" in p:
                if progress >= 1:
                    self._ramp_end_times.setdefault(slot, time_s)
                dynamic = realization(
                    self.manifest,
                    slot,
                    max(0.0, time_s - self._ramp_end_times.get(slot, time_s)),
                )
            gain = 1.0 + progress * (
                np.asarray((dynamic or p)["target_gain_rgb"]) - 1.0
            )
            offset = progress * np.asarray((dynamic or p)["target_offset_rgb"])
            if dynamic is not None:
                self._diagnostics[slot] = dict(
                    source_time_s=time_s,
                    state=dict(gain_rgb=gain.tolist(), offset_rgb=offset.tolist()),
                    driver="seeded_slow_response_drift",
                )
                if p.get("dynamic_profile") in {
                    DYNAMIC_PROFILE,
                    ENHANCED_DYNAMIC_PROFILE,
                    VISIBLE_DYNAMIC_PROFILE,
                    CHALLENGE_DYNAMIC_PROFILE,
                }:
                    self._diagnostics[slot].update(
                        driver="seeded_dwell_illumination_attenuation",
                        evidence_tier=p["dynamics"]["evidence_tier"],
                    )
            return cast(
                Array,
                np.rint(np.clip(current * gain + offset, 0, 1) * 255).astype(np.uint8),
            )
        if op == "F5_contact_shape_distortion":
            if dynamic is not None:
                return dynamic_contact_warp(payload, dynamic)
            center = tuple(float(v) for v in p["center_xy"])
            return compact_horizontal_warp(
                payload,
                center_xy=(center[0], center[1]),
                support_radius_fraction=float(p["support_radius_fraction"]),
                displacement_px=float(p["displacement_fraction"])
                * min(payload.shape[:2]),
            )
        field, markers, supported = optical_field_support(payload, p["optical"])
        if op == "F3_persistent_surface_artifact":
            yy, xx = np.mgrid[: payload.shape[0], : payload.shape[1]]
            distance = np.abs(
                yy
                - (
                    float(p["scar_slope"]) * xx
                    + payload.shape[0] * float(p["scar_intercept_fraction"])
                )
            )
            scar = np.exp(-0.5 * (distance / float(p["scar_half_width_px"])) ** 2)
            if p.get("scar_template_version") == "ranked_band_v1" and dynamic is None:
                template = p.get("spatial_calibration", {}).get("slots", {}).get(slot)
                center = (
                    (
                        float(template["center_xy"][0]),
                        float(template["center_xy"][1]),
                    )
                    if template
                    else (0.5, 0.5)
                )
                slope = float(template["slope"]) if template else 0.45
                fraction = (
                    float(
                        template["area_fractions"][
                            (self.manifest.severity_level - 1) // 2
                        ]
                    )
                    if template
                    else float(p["target_contact_coverage"])
                )
                scar = ranked_spatial_mask(payload.shape, center, fraction, slope=slope)
            if dynamic is not None:
                scar = dynamic_surface_mask(
                    payload.shape, dynamic, dynamic["area_fraction"]
                )
                response = supported & (
                    np.linalg.norm(field - self._baseline(slot), axis=-1)
                    > float(p["dynamics"]["proxy_floor"])
                )
                self._diagnostics[slot].update(
                    mask_area_fraction=float(scar.mean()),
                    contact_overlap_fraction=float(
                        np.count_nonzero(scar & response)
                        / max(1, np.count_nonzero(response))
                    ),
                )
                if dynamic.get("permanent_core"):
                    core = ranked_spatial_mask(
                        payload.shape,
                        tuple(dynamic["center_xy"]),
                        dynamic["area_fraction"],
                        slope=dynamic["baseline_slope"],
                    )
                    self._diagnostics[slot]["added_mask_area_fraction"] = float(
                        np.mean(scar & ~core)
                    )
                    self._diagnostics[slot]["permanent_core_area_fraction"] = float(
                        core.mean()
                    )
            if p.get("response_variant") == "scar_raw_rgb_v2":
                result = current + scar[..., None] * np.asarray(p["rgb_delta"])
                delivered = np.rint(np.clip(result, 0, 1) * 255).astype(np.uint8)
                delivered[scar == 0] = payload[scar == 0]
                return delivered
            result = field + scar[..., None] * np.asarray(p["rgb_delta"])
        else:
            baseline = self._baseline(slot)
            residual = field - baseline
            if op in {"F2_spatial_sensitivity_loss", "F4_local_nonresponsive_patch"}:
                dead = op == "F4_local_nonresponsive_patch"
                weight = spatial_weight(payload.shape, p, dead_patch=dead)
                lost = 1.0 if dead else 1.0 - float(p["retained_gain"])
                if dynamic is not None and op == "F2_spatial_sensitivity_loss":
                    weight = dynamic_patch_weight(payload.shape, p, dynamic)
                    lost *= dynamic["loss_scale"]
                result = field - lost * weight[..., None] * residual
            elif op == "F6_history_residual_imprint":
                if p.get("response_variant") == "memory_raw_rest_residual_v2":
                    baseline = baseline_for(slot, self.manifest, self.rest).astype(
                        np.float64
                    ) / 255.0
                    field = current
                    residual = field - baseline
                    supported = np.ones(payload.shape[:2], dtype=bool)
                previous_time, previous = self._memory.get(
                    slot,
                    (time_s - float(p["sample_period_s"]), np.zeros_like(residual)),
                )
                dt = time_s - previous_time
                if dt < 0 or not math.isfinite(dt):
                    raise ValueError("F6 source time must be finite and non-decreasing")
                if p.get("missing_history_policy") == "causal_hold_rest_v1":
                    # Explicit, versioned imputation, not recovered optical evidence.
                    # Supported source pixels alone refresh the causal field; an
                    # unseen pixel keeps the frozen rest value until first observed.
                    last_valid = self._last_valid_field.get(slot, baseline)
                    field = np.where(supported[..., None], field, last_valid)
                    residual = field - baseline
                    if dt > 0 or dynamic is None:
                        self._last_valid_field[slot] = field.copy()
                    # These values are defined by the opted-in policy. The legacy
                    # rejection path below remains unchanged for old manifests.
                    supported = np.ones(payload.shape[:2], dtype=bool)
                known_history = self._memory_support.get(
                    slot, np.ones(payload.shape[:2], dtype=bool)
                )
                # At dt == 0, beta == 1 for both tau branches: the current
                # residual contributes exactly zero. Do not poison support for
                # a value which was never written into the causal memory.
                if dt > 0:
                    known_history = known_history & supported
                unsupported_visible = ~markers & ~known_history
                if self.manifest.active(index) and np.any(unsupported_visible):
                    raise OpticalHistorySupportError(
                        slot, index, int(np.count_nonzero(unsupported_visible))
                    )
                loading = np.linalg.norm(
                    residual, axis=-1, keepdims=True
                ) > np.linalg.norm(previous, axis=-1, keepdims=True)
                tau = np.where(
                    loading,
                    float((dynamic or p)["buildup_tau_s"]),
                    float((dynamic or p)["recovery_tau_s"]),
                )
                beta = np.exp(-dt / tau)
                history = beta * previous + (1.0 - beta) * residual
                self._memory[slot] = (time_s, history)
                if p.get("dynamic_profile") in {
                    DYNAMIC_PROFILE,
                    ENHANCED_DYNAMIC_PROFILE,
                    VISIBLE_DYNAMIC_PROFILE,
                    CHALLENGE_DYNAMIC_PROFILE,
                }:
                    slow_previous = self._slow_memory.get(slot, np.zeros_like(residual))
                    slow_loading = np.linalg.norm(
                        residual, axis=-1, keepdims=True
                    ) > np.linalg.norm(slow_previous, axis=-1, keepdims=True)
                    slow_tau = np.where(
                        slow_loading,
                        float(p["buildup_tau_s"]),
                        float(p["dynamics"]["slow_recovery_tau_s"]),
                    )
                    slow_beta = np.exp(-dt / slow_tau)
                    slow = slow_beta * slow_previous + (1 - slow_beta) * residual
                    self._slow_memory[slot] = slow
                    fraction = float(p["dynamics"]["slow_history_fraction"])
                    history = (1 - fraction) * history + fraction * slow
                self._memory_support[slot] = known_history
                mix = float((dynamic or p)["history_mix"])
                result = baseline + (1.0 - mix) * residual + mix * history
                if dynamic is not None:
                    self._diagnostics[slot] = dict(
                        source_time_s=time_s,
                        dt_s=dt,
                        state=dict(
                            dynamic,
                            memory_norm=float(np.linalg.norm(history)),
                            loading_pixel_fraction=float(loading.mean()),
                            known_history_fraction=float(known_history.mean()),
                        ),
                        driver="causal_clean_rgb_rest_residual_memory",
                    )
                    if p.get("dynamic_profile") in {
                        DYNAMIC_PROFILE,
                        ENHANCED_DYNAMIC_PROFILE,
                        VISIBLE_DYNAMIC_PROFILE,
                        CHALLENGE_DYNAMIC_PROFILE,
                    }:
                        self._diagnostics[slot]["evidence_tier"] = p["dynamics"][
                            "evidence_tier"
                        ]
            elif op == "F7_high_load_saturation":
                magnitude = np.linalg.norm(residual, axis=-1, keepdims=True)
                knee = float(p["response_knee"])
                plateau = knee * float(p["plateau_width_ratio"])
                excess = np.maximum(magnitude - knee, 0.0)
                compressed = np.where(
                    magnitude <= knee,
                    magnitude,
                    knee + plateau * excess / (plateau + excess),
                )
                scale = np.divide(
                    compressed,
                    magnitude,
                    out=np.ones_like(magnitude),
                    where=magnitude > 1e-12,
                )
                result = baseline + residual * scale
            else:
                raise KeyError(op)
        if p.get("response_variant") == "memory_raw_rest_residual_v2":
            return np.rint(np.clip(result, 0, 1) * 255).astype(np.uint8)
        delivered = restore_current_markers(payload, result, markers)
        if op in {"F2_spatial_sensitivity_loss", "F4_local_nonresponsive_patch"}:
            delivered[weight == 0.0] = payload[weight == 0.0]
        return delivered
