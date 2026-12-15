"""Compile explicit shared noise contracts through the existing fault kernel.

No model, task, cohort or scheduler selection lives here. Callers supply the
original operator seed, observation cadence and task-bound calibration assets.
The returned immutable manifests plug into the existing protocol semantics.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from typing import Any

from robotactile.kernel.constants import operator_requires_rest_reference
from robotactile.kernel.contracts import canonical_hash
from robotactile.kernel.fault_timing import (
    S5_IMMEDIATE_AT_ONSET_PROFILE,
    S5_IMMEDIATE_HOLD_PROFILE,
    resolve_start_index,
)
from robotactile.kernel.manifests import FaultManifest, Observability
from robotactile.kernel.optical.dynamics import (
    CHALLENGE_DYNAMIC_PROFILE,
    DYNAMIC_OPERATORS,
    DYNAMIC_PROFILE,
    ENHANCED_DYNAMIC_PROFILE,
    LEGACY_DYNAMIC_PROFILE,
    VISIBLE_DYNAMIC_PROFILE,
)
from robotactile.kernel.severity import severity_value
from robotactile.kernel.streaming.context_dynamics import CONTEXT_OPERATORS
from robotactile.kernel.streaming.event_schedules import EVENT_OPERATORS

LEGACY_FORMAL_CONTRACT_SCHEMA = "robotactile_shared_noise_contract_v3"
FORMAL_CONTRACT_SCHEMA = "robotactile_shared_noise_contract_v4"
ENHANCED_FORMAL_CONTRACT_SCHEMA = "robotactile_shared_noise_contract_v5"
VISIBLE_FORMAL_CONTRACT_SCHEMA = "robotactile_shared_noise_contract_v6"
CHALLENGE_FORMAL_CONTRACT_SCHEMA = "robotactile_shared_noise_contract_v7"
DENSE_SOURCE_CLOCK = "dense_observation_source_time"
VISIBLE_FORMAL_DYNAMIC_OPERATORS = frozenset({
    "F3_persistent_surface_artifact", "F5_contact_shape_distortion",
    "C2_frame_misregistration", "T1_fixed_source_delay", "T3_inter_sensor_skew",
    "A2_frame_erasure",
})
LEGACY_FORMAL_DYNAMIC_OPERATORS = DYNAMIC_OPERATORS | EVENT_OPERATORS
FORMAL_DYNAMIC_OPERATORS = LEGACY_FORMAL_DYNAMIC_OPERATORS | CONTEXT_OPERATORS


def materialize_noise_contract(
    contract: Mapping[str, Any],
    *,
    observation_horizon: int,
    sample_period_s: float,
    operator_seed: int | Mapping[str, int],
    sensor_slots: tuple[str, ...],
    rest_reference_sha256: str,
    spatial_calibration: Mapping[str, Any],
    f6_missing_history_policy: str | None = None,
    onset_task: str | None = None,
    onset_seed: int | None = None,
) -> dict[str, FaultManifest | None]:
    """Materialize all declared conditions, without inventing reference assets.

    V7 explicitly enhances ten dynamic operators without upgrading older profiles.
    V6 enhances six operators and declares the actual dense source clock.
    V5 compiles mechanism_driven_v3 for ten selected operators. Historical V4
    keeps v2, V3 keeps the original nine v1 operators; V2 remains static.
    Neither historical schema is silently upgraded. F6's optional policy is an explicit
    caller choice, never inferred from a model name.

    An explicit start_index=[0, 1] draws once from onset_task/onset_seed before
    materialization. The returned manifests contain only frozen integer onsets;
    delivery never samples again and does not use the operator seed for timing.
    """
    schema = contract.get("schema")
    if schema not in {
        "robotactile_shared_s5_noise_contract_v2",
        LEGACY_FORMAL_CONTRACT_SCHEMA,
        FORMAL_CONTRACT_SCHEMA,
        ENHANCED_FORMAL_CONTRACT_SCHEMA,
        VISIBLE_FORMAL_CONTRACT_SCHEMA,
        CHALLENGE_FORMAL_CONTRACT_SCHEMA,
    }:
        raise ValueError("unsupported shared noise contract")
    formal = schema in {
        FORMAL_CONTRACT_SCHEMA,
        LEGACY_FORMAL_CONTRACT_SCHEMA,
        ENHANCED_FORMAL_CONTRACT_SCHEMA,
        VISIBLE_FORMAL_CONTRACT_SCHEMA,
        CHALLENGE_FORMAL_CONTRACT_SCHEMA,
    }
    legacy = schema == LEGACY_FORMAL_CONTRACT_SCHEMA
    visible = schema == VISIBLE_FORMAL_CONTRACT_SCHEMA
    challenge = schema == CHALLENGE_FORMAL_CONTRACT_SCHEMA
    if visible or challenge:
        clock = contract.get("observation_clock", {})
        if (
            clock.get("basis") != DENSE_SOURCE_CLOCK
            or isinstance(sample_period_s, bool)
            or not math.isfinite(sample_period_s)
            or sample_period_s <= 0
            or not math.isclose(sample_period_s, clock.get("sample_period_s", 0), rel_tol=0, abs_tol=1e-12)
        ):
            raise ValueError("noise clock must match the declared dense source cadence")
    profile = (
        CHALLENGE_DYNAMIC_PROFILE if challenge else VISIBLE_DYNAMIC_PROFILE if visible else LEGACY_DYNAMIC_PROFILE
        if legacy
        else ENHANCED_DYNAMIC_PROFILE
        if schema == ENHANCED_FORMAL_CONTRACT_SCHEMA
        else DYNAMIC_PROFILE
    )
    dynamic_operators = (
        LEGACY_FORMAL_DYNAMIC_OPERATORS if legacy else FORMAL_DYNAMIC_OPERATORS
    )
    if formal and contract.get("formal_profile", profile) != profile:
        raise ValueError("formal profile does not match shared contract schema")
    timing = contract["fault_timing"]
    start = resolve_start_index(
        timing["start_index"],
        task=onset_task,
        seed=onset_seed,
        stop=observation_horizon,
    )
    random_onset = isinstance(timing["start_index"], (list, tuple))
    immediate = timing["profile"] == S5_IMMEDIATE_HOLD_PROFILE
    if (
        type(start) is not int
        or type(observation_horizon) is not int
        or not 0 <= start < observation_horizon
        or timing["stop"] != "observation_horizon"
        or timing["temporal_startup_policy"] != "hold_first"
        or (
            immediate
            and (
                (start != 0 and not random_onset)
                or timing["f1_rise_duration_frames"] != 1
            )
        )
        or (not immediate and timing["profile"] != "ramp_then_hold_v1")
    ):
        raise ValueError("inconsistent shared fault timing")
    manifests: dict[str, FaultManifest | None] = {}
    for condition in contract["live_conditions"]:
        label, operator, registry = (
            condition["label"],
            condition["operator"],
            condition["registry"],
        )
        if label in manifests:
            raise ValueError("duplicate condition label")
        if label == "Clean":
            if (
                operator is not None
                or registry is not None
                or "f3_intensity_variant" in condition
                or "f4_area_profile" in condition
            ):
                raise ValueError("Clean must not declare a fault")
            manifests[label] = None
            continue
        level = contract["severity_level"]
        if condition["dose"] != severity_value(operator, level, registry_id=registry):
            raise ValueError(f"{label}: dose does not match the declared registry")
        parameters: dict[str, Any] = {"sample_period_s": sample_period_s}
        if visible or challenge:
            parameters["clock_basis"] = DENSE_SOURCE_CLOCK
        if "f4_area_profile" in condition:
            if schema not in {ENHANCED_FORMAL_CONTRACT_SCHEMA, VISIBLE_FORMAL_CONTRACT_SCHEMA, CHALLENGE_FORMAL_CONTRACT_SCHEMA}:
                raise ValueError("F4 area profile requires v5, v6 or v7 contract")
            parameters["f4_area_profile"] = condition["f4_area_profile"]
        if formal:
            expected_profile = profile if operator in dynamic_operators else None
            if visible and expected_profile and operator not in VISIBLE_FORMAL_DYNAMIC_OPERATORS:
                expected_profile = ENHANCED_DYNAMIC_PROFILE
            if condition.get("dynamic_profile", expected_profile) != expected_profile:
                raise ValueError(
                    f"{label}: formal contract profile cannot be overridden"
                )
            if expected_profile is not None:
                parameters["dynamic_profile"] = expected_profile
        elif "dynamic_profile" in condition:
            parameters["dynamic_profile"] = condition["dynamic_profile"]
        if "f3_intensity_variant" in condition:
            if (
                operator != "F3_persistent_surface_artifact"
                or (parameters.get("dynamic_profile"), condition["f3_intensity_variant"]) not in {
                    (ENHANCED_DYNAMIC_PROFILE, "pronounced_boundary_v1"),
                    (VISIBLE_DYNAMIC_PROFILE, "attached_boundary_v2"),
                    (CHALLENGE_DYNAMIC_PROFILE, "attached_boundary_v3"),
                }
            ):
                raise ValueError("unsupported F3 intensity variant/profile/operator")
            parameters["f3_intensity_variant"] = condition["f3_intensity_variant"]
        if operator_requires_rest_reference(
            operator,
            severity_registry=registry,
            dynamic_profile=parameters.get("dynamic_profile"),
        ):
            parameters["rest_reference_sha256"] = rest_reference_sha256
        if condition.get("task_bound_spatial_calibration"):
            parameters["spatial_calibration"] = spatial_calibration
        if operator.startswith("C2_"):
            parameters["realization"] = "registered_pixels"
        if operator.startswith("F1_") and immediate:
            # The legacy profile remains index-zero-only. New randomized
            # manifests explicitly version the same envelope at the drawn onset.
            parameters["f1_temporal_profile"] = (
                S5_IMMEDIATE_AT_ONSET_PROFILE
                if random_onset
                else S5_IMMEDIATE_HOLD_PROFILE
            )
        if operator.startswith(("T1_", "T3_")):
            parameters["temporal_schedule"] = (
                "full_episode_v1" if start == 0 else "window_to_end_v1"
            )
        elif operator.startswith("T2_") and start == 0:
            parameters["temporal_schedule"] = "fixed_duration_from_zero_v1"
        elif operator.startswith("A2_"):
            parameters["a2_end_policy"] = contract["availability"]["a2_end_policy"]
        elif operator.startswith("F6_") and f6_missing_history_policy is not None:
            parameters["missing_history_policy"] = f6_missing_history_policy
        manifest = FaultManifest(
            operator,
            level,
            operator_seed[label]
            if isinstance(operator_seed, Mapping)
            else operator_seed,
            start,
            observation_horizon,
            sensor_slots,
            Observability.BLIND,
            parameters,
            severity_registry=registry,
        )
        actual = manifest.parameters
        if operator.startswith("F1_") and (
            list(actual["target_gain_rgb"]) != condition["gain_rgb"]
            or list(actual["target_offset_rgb"]) != condition["offset_rgb"]
            or actual["rise_duration_frames"] != timing["f1_rise_duration_frames"]
        ):
            raise ValueError("F1 envelope or dose disagrees with the contract")
        if operator.startswith("T2_"):
            hold = (
                actual["event_dynamics"]["nominal_hold_duration_frames"]
                if "event_dynamics" in actual
                else actual["hold_duration_frames"]
            )
            expected_hold = timing["t2_hold_duration_frames"]
            if actual.get("dynamic_profile") not in {
                DYNAMIC_PROFILE,
                ENHANCED_DYNAMIC_PROFILE,
                CHALLENGE_DYNAMIC_PROFILE,
            }:
                expected_hold = min(observation_horizon - start, expected_hold)
            if hold != expected_hold:
                raise ValueError("T2 hold duration disagrees with the contract")
        manifests[label] = manifest
    return manifests


def fault_timing_summary(manifest: Mapping[str, Any] | None) -> dict[str, Any]:
    """Small read-only UI metadata from an actual frozen manifest, not its name."""
    if manifest is None:
        return {"operator_id": None, "start_index": None, "stop_index": None}
    parameters = manifest["parameters"]
    summary = {
        "manifest_sha256": canonical_hash(manifest),
        "operator_id": manifest["operator_id"],
        "start_index": manifest["start_index"],
        "stop_index": manifest["stop_index"],
        "contact_gated": manifest["operator_id"].startswith(("F5_", "F7_")),
    }
    for key in (
        "clock_basis",
        "sample_period_s",
        "f1_temporal_profile",
        "rise_duration_frames",
        "temporal_schedule",
        "startup_policy",
        "hold_duration_frames",
        "lag_frames",
        "skew_frames",
        "dynamic_profile",
        "f3_intensity_variant",
        "f4_area_profile",
        "f4_area_dynamics",
        "schedule_horizon",
        "dynamics",
        "event_dynamics",
        "context_dynamics",
    ):
        if key in parameters:
            summary[key] = parameters[key]
    return summary
