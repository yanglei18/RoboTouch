"""Formal contract integration and static-history regression fixtures."""

import json
from dataclasses import replace
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from robotactile.kernel.contracts import (
    ContactPhase,
    EvaluationRecord,
    array_sha256,
    build_evaluation_record,
)
from robotactile.kernel.fixtures import (
    make_synthetic_episode,
    make_synthetic_rest_references,
)
from robotactile.kernel.manifests import FaultManifest, Observability
from robotactile.kernel.rest_references import RestReferenceBundle
from robotactile.kernel.runtime import apply_fault
from robotactile.noise_contract import materialize_noise_contract

PROFILE = "mechanism_driven_v1"
OPERATORS = {
    "F3": "F3_persistent_surface_artifact",
    "F4": "F4_local_nonresponsive_patch",
    "F5": "F5_contact_shape_distortion",
    "F6": "F6_history_residual_imprint",
    "F7": "F7_high_load_saturation",
    "T1": "T1_fixed_source_delay",
}


def optical_fixture(
    length: int = 48,
    period: float = 0.05,
    origin: float = 0.0,
    constant: bool = False,
) -> tuple[tuple[EvaluationRecord, ...], RestReferenceBundle]:
    yy, xx = np.mgrid[:48, :48]
    texture = 120 + 9 * np.sin(xx * 0.8) + 7 * np.cos(yy * 0.6)
    base = np.repeat(texture[..., None], 3, axis=2).astype(np.uint8)
    rest = replace(
        make_synthetic_rest_references(), payloads={s: base for s in ("left", "right")}
    )
    records = []
    for index, record in enumerate(make_synthetic_episode(length)):
        phase = ContactPhase.SUSTAINED if 3 <= index < length - 8 else ContactPhase.FREE
        bump = 45 * np.exp(-((xx - 24) ** 2 + (yy - 24) ** 2) / 200)
        amplitude = 1 if constant else 0.65 + 0.35 * np.sin(index * 0.31) ** 2
        payload = np.rint(
            base
            + (
                bump[..., None] * amplitude * np.array([1, 0.7, 0.5])
                if phase is ContactPhase.SUSTAINED
                else 0
            )
        ).astype(np.uint8)
        time_s = origin + index * period
        sensors = tuple(
            replace(s, payload=payload, delivery_time_s=time_s)
            for s in record.observation.tactile
        )
        provenance = tuple(
            replace(
                p,
                source_time_s=time_s,
                phase=phase,
                payload_sha256=array_sha256(payload),
            )
            for p in record.provenance
        )
        records.append(
            build_evaluation_record(
                replace(record.observation, tactile=sensors), provenance
            )
        )
    return tuple(records), rest


def manifest_for(
    code: str,
    rest: RestReferenceBundle,
    *,
    dynamic: bool = False,
    seed: int = 17,
    stop: int = 44,
) -> FaultManifest:
    parameters: dict[str, Any] = {"sample_period_s": 0.05}
    if code in {"F3", "F4", "F6", "F7"} or (dynamic and code == "F5"):
        parameters["rest_reference_sha256"] = rest.sha256
    if code == "T1":
        parameters["temporal_schedule"] = "window_to_end_v1"
    if dynamic:
        parameters["dynamic_profile"] = PROFILE
    registry = (
        "optical_contact_stress_v2" if dynamic and code == "F3" else "optical_marker_v1"
    )
    if dynamic and code == "F3":
        parameters["spatial_calibration"] = {
            "version": "frozen_contact_scar_v1",
            "source_sha256": "a" * 64,
            "slots": {
                slot: {
                    "center_xy": [0.5, 0.5],
                    "slope": 0.0,
                    "area_fractions": [0.3, 0.6, 0.85],
                }
                for slot in ("left", "right")
            },
        }
    return FaultManifest(
        OPERATORS[code],
        5,
        seed,
        5,
        stop,
        ("left", "right"),
        Observability.BLIND,
        parameters,
        severity_registry=registry,
    )


@pytest.mark.parametrize("code", OPERATORS)
def test_legacy_hashes_are_unchanged(code):
    expected = json.loads(
        (Path(__file__).parent / "fixtures/dynamic_noise_legacy.json").read_text()
    )[code]
    clean, rest = optical_fixture()
    manifest = manifest_for(code, rest)
    result = apply_fault(clean, manifest, rest)
    assert manifest.sha256 == expected["manifest_sha256"]
    assert result.trace_sha256 == expected["trace_sha256"]
    assert list(result.validation.failure_codes) == expected["failure_codes"]


def contract_and_inputs(schema="robotactile_shared_noise_contract_v3", start=0):
    contract = json.loads(
        (
            Path(__file__).parents[1]
            / "examples/protocols/s5_index0_availability_v1.json"
        ).read_text()
    )
    contract["schema"] = schema
    if schema == "robotactile_shared_noise_contract_v3":
        contract["formal_profile"] = PROFILE
    elif schema == "robotactile_shared_noise_contract_v4":
        contract["formal_profile"] = "mechanism_driven_v2"
    contract["fault_timing"]["start_index"] = start
    _, rest = optical_fixture()
    return contract, dict(
        observation_horizon=500,
        sample_period_s=0.05,
        operator_seed=17,
        sensor_slots=("left", "right"),
        rest_reference_sha256=rest.sha256,
        spatial_calibration=manifest_for("F3", rest, dynamic=True).to_dict()[
            "parameters"
        ]["spatial_calibration"],
    )


@pytest.mark.parametrize("start", [0, [0, 1]])
def test_formal_contract_compiles_nine_mechanisms_without_changing_other_five(start):
    from robotactile.noise_contract import (
        LEGACY_FORMAL_DYNAMIC_OPERATORS as FORMAL_DYNAMIC_OPERATORS,
    )

    contract, inputs = contract_and_inputs(start=start)
    inputs.update(onset_task="lift_bottle", onset_seed=2026101011)
    compiled = materialize_noise_contract(contract, **inputs)
    contract["schema"] = "robotactile_shared_s5_noise_contract_v2"
    historical = materialize_noise_contract(contract, **inputs)
    assert len(compiled) == 15
    count = 0
    for label, manifest in compiled.items():
        if manifest is None:
            continue
        if manifest.operator_id in FORMAL_DYNAMIC_OPERATORS:
            count += 1
            assert manifest.parameters["dynamic_profile"] == PROFILE
            assert manifest.sha256 != historical[label].sha256
        else:
            assert manifest.sha256 == historical[label].sha256
        assert FaultManifest.from_dict(manifest.to_dict()).sha256 == manifest.sha256
        assert manifest.reparameterized().sha256 == manifest.sha256
    assert count == 9
    assert "rest_reference_sha256" in compiled["F5-s5"].parameters
    assert {m.start_index for m in compiled.values() if m} <= {0, 1}


@pytest.mark.parametrize(
    "label,field",
    [
        ("F1-s5", "dynamics"),
        ("F3-s5", "dynamics"),
        ("F5-s5", "dynamics"),
        ("A2-s5", "erased_offsets"),
        ("T1-s5", "source_index_map"),
        ("T2-s5", "freeze_intervals"),
        ("T3-s5", "source_index_map"),
    ],
)
def test_compiled_instance_tampering_is_rejected(label, field):
    contract, inputs = contract_and_inputs()
    document = materialize_noise_contract(contract, **inputs)[label].to_dict()
    document["parameters"][field] = {}
    with pytest.raises((ValueError, TypeError)):
        FaultManifest.from_dict(document)


@pytest.mark.parametrize("label", ["A2-s5", "T1-s5", "T2-s5", "T3-s5"])
def test_event_horizon_cannot_be_rewritten_to_actual_termination(label):
    contract, inputs = contract_and_inputs()
    manifest = materialize_noise_contract(contract, **inputs)[label]
    with pytest.raises(ValueError, match="schedule_horizon"):
        manifest.reparameterized(stop_index=200)
    assert manifest.stop_index == 500


def test_formal_profile_cannot_be_downgraded_or_added_to_unchanged_noise():
    contract, inputs = contract_and_inputs()
    contract["live_conditions"][1]["dynamic_profile"] = "bounded_correlated_v1"
    with pytest.raises(ValueError, match="cannot be overridden"):
        materialize_noise_contract(contract, **inputs)
    del contract["live_conditions"][1]["dynamic_profile"]
    contract["live_conditions"][4]["dynamic_profile"] = PROFILE
    with pytest.raises(ValueError, match="cannot be overridden"):
        materialize_noise_contract(contract, **inputs)


@pytest.mark.parametrize("code", OPERATORS)
def test_retired_dynamic_profile_has_no_fallback(code):
    _, rest = optical_fixture()
    document = manifest_for(code, rest).to_dict()
    document["parameters"]["dynamic_profile"] = "bounded_correlated_v1"
    with pytest.raises(ValueError):
        FaultManifest.from_dict(document)


@pytest.mark.parametrize("code", ["F3", "F5", "F6"])
def test_optical_formal_roundtrip_is_independent_of_clock_origin(code):
    clean, rest = optical_fixture()
    shifted, _ = optical_fixture(origin=42.0)
    manifest = manifest_for(code, rest, dynamic=True)
    before = manifest.to_dict()
    normal, translated = (
        apply_fault(clean, manifest, rest),
        apply_fault(shifted, manifest, rest),
    )
    assert normal.validation.passed
    assert translated.validation.passed
    assert manifest.to_dict() == before
    for a, b in zip(normal.records, translated.records, strict=True):
        for slot in ("left", "right"):
            np.testing.assert_array_equal(
                a.observation.sensor(slot).payload, b.observation.sensor(slot).payload
            )
