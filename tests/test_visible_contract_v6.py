"""Local v6 integration, clock rejection and legacy compatibility boundaries."""

import json
from dataclasses import replace
from pathlib import Path

import numpy as np
import pytest
from test_dense_source_clock import request_for_clock
from test_dynamic_noise import contract_and_inputs, optical_fixture

from robotactile.integrations.univtac_requests import loading
from robotactile.integrations.univtac_requests.contracts import LivePolicyKind
from robotactile.integrations.univtac_requests.trials import Condition
from robotactile.kernel.manifests import FaultManifest
from robotactile.kernel.optical.f4_area import VISIBLE_F4_AREA_PROFILE, requested_area
from robotactile.kernel.runtime import apply_fault
from robotactile.kernel.streaming.context_dynamics import validate_context_schedule
from robotactile.kernel.streaming.session import StreamingFaultSession
from robotactile.noise_contract import fault_timing_summary, materialize_noise_contract

TEMPLATE = Path(__file__).parents[1] / "examples/protocols/mechanism_driven_v4.json"


def setup(length=41):
    contract = json.loads(TEMPLATE.read_text())
    _, inputs = contract_and_inputs()
    clean, rest = optical_fixture(length, period=1 / 60)
    inputs.update(observation_horizon=length, sample_period_s=1 / 60,
                  rest_reference_sha256=rest.sha256)
    return contract, inputs, clean, rest


def test_v6_compiles_all14_roundtrips_and_fixed_doses():
    contract, inputs, _, _ = setup(601)
    current = materialize_noise_contract(contract, **inputs)
    assert len(current) == 15 and current["Clean"] is None
    visible = {"F3-s5", "F5-s5", "T1-s5", "T3-s5", "C2-s5", "A2-s5"}
    for label, manifest in current.items():
        if manifest is None:
            continue
        assert manifest.start_index == 1 and manifest.stop_index == 601
        assert manifest.parameters["sample_period_s"] == 1 / 60
        assert manifest.parameters["clock_basis"] == "dense_observation_source_time"
        summary = fault_timing_summary(manifest.to_dict())
        assert summary["clock_basis"] == "dense_observation_source_time"
        assert summary["sample_period_s"] == 1 / 60
        assert FaultManifest.from_dict(manifest.to_dict()).sha256 == manifest.sha256
        assert manifest.reparameterized().sha256 == manifest.sha256
        if label in visible:
            assert manifest.parameters["dynamic_profile"] == "mechanism_driven_v4"
        elif label in {"F1-s5", "F2-s5", "F6-s5", "T2-s5"}:
            assert manifest.parameters["dynamic_profile"] == "mechanism_driven_v3"
        else:
            assert "dynamic_profile" not in manifest.parameters
    assert current["F4-s5"].parameters["f4_area_dynamics"]["max_area_fraction"] == .9
    assert len(current["A2-s5"].parameters["erased_offsets"]) == 510
    assert current["T1-s5"].parameters["lag_frames"] == 96
    assert current["T3-s5"].parameters["skew_frames"] == 96


@pytest.mark.parametrize("label", [f"{g}{i}-s5" for g, n in [("F", 7), ("T", 3), ("C", 2), ("A", 2)] for i in range(1, n + 1)])
def test_v6_all14_independent_delivery(label):
    contract, inputs, clean, rest = setup()
    manifest = materialize_noise_contract(contract, **inputs)[label]
    result = apply_fault(clean, manifest, rest)
    assert result.validation.passed, result.validation


def test_v6_compile_rejects_legacy_120hz_cadence():
    contract, inputs, _, _ = setup()
    inputs["sample_period_s"] = 1 / 120
    with pytest.raises(ValueError, match="clock"):
        materialize_noise_contract(contract, **inputs)


def test_runtime_refuses_v6_clock_on_retrained_10hz_backend(tmp_path, monkeypatch):
    contract, inputs, _, _ = setup()
    fault = materialize_noise_contract(contract, **inputs)["F4-s5"]
    request = replace(
        request_for_clock(tmp_path, LivePolicyKind.N0, 4),
        condition=Condition.FAULTED, fault_manifest_path=tmp_path / "fault.json",
    )
    monkeypatch.setattr(loading, "_load_fault", lambda _: fault)
    with pytest.raises(ValueError, match="clock disagrees with backend"):
        loading.load_live_univtac_run(request)


@pytest.mark.parametrize("label", ["F3-s5", "T1-s5"])
def test_legacy_120hz_contract_rejected_before_new_n0_runtime(tmp_path, monkeypatch, label):
    contract, inputs = contract_and_inputs(schema="robotactile_shared_noise_contract_v4")
    inputs["sample_period_s"] = 1 / 120
    fault = materialize_noise_contract(contract, **inputs)[label]
    assert "clock_basis" not in fault.parameters
    request = replace(
        request_for_clock(tmp_path, LivePolicyKind.N0, 12),
        condition=Condition.FAULTED, fault_manifest_path=tmp_path / "old-fault.json",
    )
    monkeypatch.setattr(loading, "_load_fault", lambda _: fault)
    with pytest.raises(ValueError, match="clock disagrees with backend"):
        loading.load_live_univtac_run(request)


@pytest.mark.parametrize("label", ["F3-s5", "F4-s5", "C2-s5", "A2-s5", "F7-s5"])
def test_v6_actual_source_cadence_checked_for_nontemporal_operators(label):
    contract, inputs, _, rest = setup()
    manifest = materialize_noise_contract(contract, **inputs)[label]
    records, _ = optical_fixture(41, period=1 / 120)
    session = StreamingFaultSession(manifest, rest)
    session.deliver_one(records[0])
    with pytest.raises(ValueError, match="cadence"):
        session.deliver_one(records[1])


def test_visible_f4_bounds_endpoints_and_faster_changes():
    times = np.arange(0, 5, 1 / 60)
    areas = np.array([requested_area(17, "left", t, profile=VISIBLE_F4_AREA_PROFILE) for t in times])
    assert areas.min() == .5 and areas.max() == .9
    assert np.count_nonzero(areas == .9) > 10
    assert np.count_nonzero(np.diff(np.sign(areas - .7))) >= 6
    assert np.max(abs(np.diff(areas))) < .04


def test_visible_context_has_contiguous_bounded_frequent_stick_slip():
    contract, inputs, _, _ = setup(601)
    manifest = materialize_noise_contract(contract, **inputs)["C2-s5"]
    parameters = manifest.to_dict()["parameters"]
    validate_context_schedule(1, 601, parameters)
    events = parameters["context_dynamics"]["events"]
    assert len(events) >= 10
    assert parameters["translation_xy_px"] == [96, 0]
    assert all(24 <= abs(e["perpendicular_px"]) <= 36 for e in events)
    assert all(3 <= abs(e["rotation_deg"]) <= 6 for e in events)
    parameters["context_dynamics"]["events"][0]["rotation_deg"] = 7
    with pytest.raises(ValueError, match="slip/stick"):
        validate_context_schedule(1, 601, parameters)
