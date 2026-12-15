"""New preparation is explicit; historical manifests and static faults stay frozen."""

import json
from pathlib import Path

import pytest
from test_dynamic_noise import contract_and_inputs, optical_fixture

from robotactile.kernel.manifests import FaultManifest
from robotactile.kernel.runtime import apply_fault
from robotactile.noise_contract import materialize_noise_contract

TEMPLATE = Path(__file__).parents[1] / "examples/protocols/mechanism_driven_v3.json"


def inputs_and_contract(length=32):
    _, inputs = contract_and_inputs()
    clean, rest = optical_fixture(length)
    inputs.update(observation_horizon=length, rest_reference_sha256=rest.sha256)
    return json.loads(TEMPLATE.read_text()), inputs, clean, rest


def test_v5_full_roundtrip_preserves_static_and_explicit_timing():
    contract, inputs, _, _ = inputs_and_contract()
    current = materialize_noise_contract(contract, **inputs)
    contract["schema"] = "robotactile_shared_noise_contract_v4"
    contract["formal_profile"] = "mechanism_driven_v2"
    old = materialize_noise_contract(contract, **inputs)
    assert len(current) == 15
    for label, manifest in current.items():
        if manifest is None:
            continue
        assert manifest.start_index == 5
        assert manifest.stop_index == 32
        assert FaultManifest.from_dict(manifest.to_dict()).sha256 == manifest.sha256
        assert manifest.reparameterized().sha256 == manifest.sha256
        if label in {"F4-s5", "F7-s5", "C1-s5", "A1-s5"}:
            assert manifest.sha256 == old[label].sha256
        else:
            assert manifest.parameters["dynamic_profile"] == "mechanism_driven_v3"
            assert manifest.sha256 != old[label].sha256
    assert current["F1-s5"].parameters["rise_duration_frames"] == 6
    assert current["T2-s5"].parameters["event_dynamics"]["nominal_hold_duration_frames"] == 48


@pytest.mark.parametrize("label", [f"{g}{i}-s5" for g, n in [("F", 7), ("T", 3), ("C", 2), ("A", 2)] for i in range(1, n + 1)])
def test_v5_all14_independent_delivery(label):
    contract, inputs, clean, rest = inputs_and_contract()
    manifest = materialize_noise_contract(contract, **inputs)[label]
    result = apply_fault(clean, manifest, rest)
    assert result.validation.passed, result.validation


def test_v5_wrong_profile_and_compiled_tampering_rejected():
    contract, inputs, _, _ = inputs_and_contract()
    contract["formal_profile"] = "mechanism_driven_v2"
    with pytest.raises(ValueError, match="profile"):
        materialize_noise_contract(contract, **inputs)
    contract["formal_profile"] = "mechanism_driven_v3"
    manifests = materialize_noise_contract(contract, **inputs)
    for label, key in [("F3-s5", "dynamics"), ("C2-s5", "context_dynamics"), ("A2-s5", "event_dynamics")]:
        document = manifests[label].to_dict()
        document["parameters"][key]["unapproved"] = True
        with pytest.raises(ValueError):
            FaultManifest.from_dict(document)


def test_v5_random_onset_is_one_draw_not_per_frame():
    contract, inputs, _, _ = inputs_and_contract()
    contract["fault_timing"]["start_index"] = [0, 1]
    inputs.update(onset_task="lift_bottle", onset_seed=2026101117)
    manifests = materialize_noise_contract(contract, **inputs)
    onsets = {m.start_index for m in manifests.values() if m is not None}
    assert len(onsets) == 1 and onsets <= {0, 1}
    assert manifests == materialize_noise_contract(contract, **inputs)
