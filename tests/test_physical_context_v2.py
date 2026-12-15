"""V4 integration, independent C2 realization and frozen historical boundaries."""

from dataclasses import replace

import numpy as np
import pytest
from test_dynamic_noise import contract_and_inputs, optical_fixture

from robotactile.kernel.contracts import array_sha256, build_evaluation_record
from robotactile.kernel.manifests import FaultManifest
from robotactile.kernel.reference_signatures import expected_pixel_payloads
from robotactile.kernel.runtime import apply_fault
from robotactile.kernel.streaming import StreamingFaultSession
from robotactile.noise_contract import materialize_noise_contract


def compiled(length=40, period=0.25):
    contract, inputs = contract_and_inputs("robotactile_shared_noise_contract_v4")
    records, rest = optical_fixture(length, period)
    yy, xx = np.mgrid[:80, :160]
    base = np.full((80, 160, 3), 80, dtype=np.uint8)
    rest = replace(rest, payloads={slot: base for slot in ("left", "right")})
    # Constant nonuniform input isolates camera motion from contact motion.
    payload = np.stack((xx, 2 * yy, xx // 2 + yy), axis=-1).astype(np.uint8)
    rebuilt = []
    for record in records:
        sensors = tuple(replace(s, payload=payload) for s in record.observation.tactile)
        provenance = tuple(
            replace(p, payload_sha256=array_sha256(payload)) for p in record.provenance
        )
        rebuilt.append(
            build_evaluation_record(
                replace(record.observation, tactile=sensors), provenance
            )
        )
    inputs.update(
        observation_horizon=length,
        sample_period_s=period,
        rest_reference_sha256=rest.sha256,
    )
    return tuple(rebuilt), rest, materialize_noise_contract(contract, **inputs)


def test_v4_compiles_ten_and_preserves_four_static_hashes():
    contract, inputs = contract_and_inputs("robotactile_shared_noise_contract_v4")
    current = materialize_noise_contract(contract, **inputs)
    contract["schema"] = "robotactile_shared_s5_noise_contract_v2"
    historical = materialize_noise_contract(contract, **inputs)
    assert (
        sum(
            m is not None
            and m.parameters.get("dynamic_profile") == "mechanism_driven_v2"
            for m in current.values()
        )
        == 10
    )
    for name in ("F4-s5", "F7-s5", "C1-s5", "A1-s5"):
        assert current[name].sha256 == historical[name].sha256
    for manifest in current.values():
        if manifest is not None:
            assert FaultManifest.from_dict(manifest.to_dict()).sha256 == manifest.sha256
            assert manifest.reparameterized().sha256 == manifest.sha256


def test_short_window_censors_t2_without_weakening_nominal():
    _, _, manifests = compiled(length=12)
    spec = manifests["T2-s5"].parameters["event_dynamics"]
    assert spec["nominal_hold_duration_frames"] == 48
    assert manifests["T2-s5"].parameters["censored_intervals"]


def test_c2_rigid_surrogate_independent_validation_and_repeatability():
    records, rest, manifests = compiled()
    manifest = manifests["C2-s5"]
    first = apply_fault(records, manifest, rest)
    second = apply_fault(records, manifest, rest)
    assert first.validation.passed
    assert first.trace_sha256 == second.trace_sha256
    assert not np.array_equal(
        first.records[0].observation.sensor("left").payload,
        first.records[3].observation.sensor("left").payload,
    )
    reference = expected_pixel_payloads(records, manifest, rest)
    for (index, slot), payload in reference.items():
        assert np.array_equal(
            first.records[index].observation.sensor(slot).payload, payload
        )
    session = StreamingFaultSession(manifest, rest)
    for record in records:
        session.deliver_one(record)
        state = session.last_diagnostics["slots"]["left"]["context"]
        assert state["translation_norm_px"] >= 96
        assert abs(state["translation_xy_px"][1]) <= 20
        assert abs(state["rotation_deg"]) <= 3
        assert 0 <= state["rest_filled_border_fraction"] <= 1
        assert "not_measured" in state["excitation"]


def test_c2_repeated_source_clock_does_not_advance_and_regression_rejected():
    records, rest, manifests = compiled()
    session = StreamingFaultSession(manifests["C2-s5"], rest)
    first = session.deliver_one(records[0])
    repeated = build_evaluation_record(
        records[1].observation,
        tuple(replace(p, source_time_s=0.0) for p in records[1].provenance),
    )
    second = session.deliver_one(repeated)
    assert np.array_equal(
        first.observation.sensor("left").payload,
        second.observation.sensor("left").payload,
    )
    session.deliver_one(records[2])
    backwards = build_evaluation_record(
        records[3].observation,
        tuple(replace(p, source_time_s=0.1) for p in records[3].provenance),
    )
    with pytest.raises(ValueError, match="backwards"):
        session.deliver_one(backwards)


def test_c2_tamper_rejected_and_seed_changes_event_lineage():
    _, _, manifests = compiled()
    manifest = manifests["C2-s5"]
    modified = manifest.to_dict()
    modified["parameters"]["context_dynamics"]["events"][0]["perpendicular_px"] = 200
    with pytest.raises(ValueError, match="does not match"):
        FaultManifest.from_dict(modified)
    contract, inputs = contract_and_inputs("robotactile_shared_noise_contract_v4")
    a = materialize_noise_contract(contract, **inputs)["C2-s5"]
    b = materialize_noise_contract(contract, **dict(inputs, operator_seed=18))["C2-s5"]
    assert a.parameters["context_dynamics"] != b.parameters["context_dynamics"]


def test_v4_profile_cannot_mislabel_v1():
    contract, inputs = contract_and_inputs("robotactile_shared_noise_contract_v4")
    contract["formal_profile"] = "mechanism_driven_v1"
    with pytest.raises(ValueError, match="profile"):
        materialize_noise_contract(contract, **inputs)
