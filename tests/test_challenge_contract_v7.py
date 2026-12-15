"""Explicit v5 integration and unchanged static/legacy contracts."""

import json
from pathlib import Path

import pytest
from test_visible_contract_v6 import setup

from robotactile.kernel.manifests import FaultManifest
from robotactile.kernel.runtime import apply_fault
from robotactile.noise_contract import materialize_noise_contract

TEMPLATE = Path(__file__).parents[1] / "examples/protocols/mechanism_driven_v5.json"


def make(length=61):
    old, inputs, clean, rest = setup(length)
    new = json.loads(TEMPLATE.read_text())
    return old, new, inputs, clean, rest


def test_v7_contract_doses_static_identity_and_roundtrip():
    old, new, inputs, _, _ = make(601)
    previous = materialize_noise_contract(old, **inputs)
    current = materialize_noise_contract(new, **inputs)
    assert set(previous) == set(current) and len(current) == 15
    for label, value in current.items():
        if value is None:
            continue
        assert value.start_index == 1 and value.stop_index == 601
        assert value.parameters["clock_basis"] == "dense_observation_source_time"
        assert value.sha256 == FaultManifest.from_dict(value.to_dict()).sha256
        assert value.sha256 == value.reparameterized().sha256
        if label in {"F7-s5", "C1-s5", "A1-s5"}:
            assert value.sha256 == previous[label].sha256
        elif label != "F4-s5":
            assert value.parameters["dynamic_profile"] == "mechanism_driven_v5"
    assert current["F4-s5"].parameters["f4_area_dynamics"]["max_area_fraction"] == .9
    assert len(current["A2-s5"].parameters["erased_offsets"]) == 510
    assert current["T1-s5"].parameters["lag_frames"] == 96
    assert current["T2-s5"].parameters["event_dynamics"]["nominal_hold_duration_frames"] == 72
    assert current["T3-s5"].parameters["skew_frames"] == 96


@pytest.mark.parametrize("label", [f"{g}{i}-s5" for g, n in (("F", 7), ("T", 3), ("C", 2), ("A", 2)) for i in range(1, n + 1)])
def test_all14_v7_independent_delivery(label):
    _, new, inputs, clean, rest = make()
    manifest = materialize_noise_contract(new, **inputs)[label]
    result = apply_fault(clean, manifest, rest)
    assert result.validation.passed, result.validation


def test_v7_rejects_wrong_clock_and_profile():
    _, new, inputs, _, _ = make()
    inputs["sample_period_s"] = 1 / 120
    with pytest.raises(ValueError, match="clock"):
        materialize_noise_contract(new, **inputs)
    inputs["sample_period_s"] = 1 / 60
    new["formal_profile"] = "mechanism_driven_v4"
    with pytest.raises(ValueError, match="profile"):
        materialize_noise_contract(new, **inputs)
