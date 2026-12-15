"""Fixed index-one preparation retains the selected mechanism and dose contracts."""

import json
import runpy
from copy import deepcopy
from pathlib import Path

import numpy as np
import pytest
from test_enhanced_contract_v5 import inputs_and_contract

from robotactile.kernel.contracts import delivered_hash
from robotactile.kernel.manifests import FaultManifest
from robotactile.kernel.optical.delivery import OpticalDelivery
from robotactile.kernel.optical.dynamics import realization
from robotactile.kernel.runtime import apply_fault
from robotactile.kernel.severity import severity_value
from robotactile.noise_contract import materialize_noise_contract

PROTOCOLS = Path(__file__).parents[1] / "examples/protocols"
STEM = "mechanism_driven_v3_f3_pronounced_f4_dynamic50_80_a2_60"
OLD = PROTOCOLS / f"{STEM}.json"
NEW = PROTOCOLS / f"{STEM}_index1.json"
LABELS = tuple(
    f"{group}{index}-s5"
    for group, count in (("F", 7), ("T", 3), ("C", 2), ("A", 2))
    for index in range(1, count + 1)
)


def test_template_changes_only_identity_and_fixed_onset() -> None:
    old_bytes, new_bytes = OLD.read_bytes(), NEW.read_bytes()
    assert new_bytes == old_bytes.replace(b"index5", b"index1").replace(
        b'"start_index": 5', b'"start_index": 1'
    )
    old, new = json.loads(old_bytes), json.loads(new_bytes)
    assert type(new["fault_timing"]["start_index"]) is int
    assert new["fault_timing"]["start_index"] == 1
    assert new["source_canonical_id"] == old["source_canonical_id"].replace(
        "index5", "index1"
    )
    new["fault_timing"]["start_index"] = 5
    new["source_canonical_id"] = old["source_canonical_id"]
    assert new == old


def test_all14_fixed_manifests_ignore_sampling_context_and_roundtrip() -> None:
    _, inputs, _, _ = inputs_and_contract()
    contract = json.loads(NEW.read_text())
    before = deepcopy((contract, inputs))
    manifests = materialize_noise_contract(contract, **inputs)
    assert set(manifests) == {"Clean", *LABELS}
    assert manifests["Clean"] is None
    for task, seed in (("lift_bottle", 0), ("lift_bottle", 99), ("insert_HDMI", 17)):
        contextual = materialize_noise_contract(
            contract, **inputs, onset_task=task, onset_seed=seed
        )
        assert contextual == manifests
    assert materialize_noise_contract(contract, **inputs) == manifests
    assert (contract, inputs) == before
    for label in LABELS:
        manifest = manifests[label]
        assert manifest.start_index == 1
        assert not manifest.active(0)
        assert manifest.active(1)
        assert manifest.stop_index == inputs["observation_horizon"]
        assert FaultManifest.from_dict(manifest.to_dict()).sha256 == manifest.sha256
        assert manifest.reparameterized().sha256 == manifest.sha256


def test_selected_strengths_and_profiles_are_preserved() -> None:
    _, inputs, _, _ = inputs_and_contract()
    old = materialize_noise_contract(json.loads(OLD.read_text()), **inputs)
    new = materialize_noise_contract(json.loads(NEW.read_text()), **inputs)
    for label in LABELS:
        assert new[label].operator_id == old[label].operator_id
        assert new[label].severity_registry == old[label].severity_registry
        assert new[label].severity_level == old[label].severity_level
        assert new[label].operator_seed == old[label].operator_seed
    f1 = new["F1-s5"].parameters
    assert f1["rise_duration_frames"] == 6
    assert f1["target_gain_rgb"] == (0.04, 0.12, 0.30)
    assert f1["target_offset_rgb"] == (0, 0.01, -0.03)
    assert f1["dynamic_profile"] == "mechanism_driven_v3"
    f3 = new["F3-s5"].parameters
    assert f3["f3_intensity_variant"] == "pronounced_boundary_v1"
    assert f3["dynamics"] == old["F3-s5"].parameters["dynamics"]
    assert f3["dynamics"]["maximum_drag_bend_fraction"] == 0.18
    assert f3["dynamics"]["state_tau_s"] == 0.12
    assert f3["dynamics"]["release_tau_s"] == 0.6
    assert f3["spatial_calibration"] == old["F3-s5"].parameters["spatial_calibration"]
    f4 = new["F4-s5"].parameters
    assert f4["f4_area_profile"] == "intermittent_boundary_50_80_v1"
    assert f4["f4_area_dynamics"] == old["F4-s5"].parameters["f4_area_dynamics"]
    assert f4["f4_area_dynamics"]["min_area_fraction"] == 0.5
    assert f4["f4_area_dynamics"]["max_area_fraction"] == 0.8
    a2 = new["A2-s5"]
    assert severity_value(a2.operator_id, 5, registry_id=a2.severity_registry) == 0.6


def test_batch_preparation_keeps_one_fixed_protocol_and_the_seed_cohort() -> None:
    helper = runpy.run_path(
        str(PROTOCOLS.parent / "deployment" / "prepare_noise_batch.py")
    )["noise_protocol_variants"]
    _, inputs, _, _ = inputs_and_contract()
    contract = json.loads(NEW.read_text())
    seeds = [0, 17, 99]
    labels = ["Clean", *LABELS]
    document = {
        "id": "local-fixed-onset-test",
        "tasks": ["lift_bottle"],
        "seeds": seeds,
        "semantics": {
            "component_cases": [
                {"seed": seed, "options": {"model": "unchanged"}} for seed in seeds
            ],
            "condition_order_by_seed": {str(seed): labels for seed in seeds},
            "model_checkpoint_sha256": "b" * 64,
        },
    }
    before = deepcopy((document, contract, inputs))
    variants = helper(document, contract, inputs)
    assert len(variants) == 1
    assert variants[0]["seeds"] == seeds
    assert variants[0]["tasks"] == document["tasks"]
    semantics = variants[0]["semantics"]
    for key, value in document["semantics"].items():
        assert semantics[key] == value
    assert "fault_onset_sampling" not in semantics
    expected = materialize_noise_contract(contract, **inputs)
    assert semantics["manifests"] == {
        label: manifest.to_dict() if manifest else None
        for label, manifest in expected.items()
    }
    assert semantics["manifests"]["Clean"] is None
    assert {semantics["manifests"][label]["start_index"] for label in LABELS} == {1}
    assert variants == helper(document, contract, inputs)
    assert (document, contract, inputs) == before


@pytest.mark.parametrize("label", LABELS)
def test_all14_preserve_index_zero_and_replay_deterministically(label: str) -> None:
    _, inputs, clean, rest = inputs_and_contract()
    manifest = materialize_noise_contract(json.loads(NEW.read_text()), **inputs)[label]
    result = apply_fault(clean, manifest, rest)
    assert result.validation.passed, result.validation
    assert delivered_hash(
        result.records[0].observation, result.records[0].provenance
    ) == delivered_hash(clean[0].observation, clean[0].provenance)
    repeated = apply_fault(clean, FaultManifest.from_dict(manifest.to_dict()), rest)
    assert result.trace_sha256 == repeated.trace_sha256


def test_f1_starts_at_one_with_the_original_six_frame_ramp() -> None:
    _, inputs, clean, rest = inputs_and_contract()
    manifest = materialize_noise_contract(json.loads(NEW.read_text()), **inputs)["F1-s5"]
    delivery = OpticalDelivery(manifest, rest)
    for index, source in enumerate(clean[:7]):
        actual = delivery.deliver(source)
        for slot in manifest.sensor_slots:
            original = source.observation.sensor(slot).payload
            if index == 0:
                expected = original
            else:
                target = realization(manifest, slot, 0.0)
                progress = index / 6
                gain = 1 + progress * (np.asarray(target["target_gain_rgb"]) - 1)
                offset = progress * np.asarray(target["target_offset_rgb"])
                expected = np.rint(
                    np.clip(original.astype(np.float64) / 255 * gain + offset, 0, 1)
                    * 255
                ).astype(np.uint8)
                assert not np.array_equal(expected, original)
            np.testing.assert_array_equal(actual.observation.sensor(slot).payload, expected)


def test_f4_first_eligible_delivery_is_index_one() -> None:
    _, inputs, clean, rest = inputs_and_contract()
    manifest = materialize_noise_contract(json.loads(NEW.read_text()), **inputs)["F4-s5"]
    delivery = OpticalDelivery(manifest, rest)
    assert delivery.deliver(clean[0]) is clean[0]
    assert delivery.last_diagnostics == {}
    active = delivery.deliver(clean[1])
    for slot in manifest.sensor_slots:
        assert delivery.last_diagnostics[slot]["source_elapsed_s"] == 0
        assert delivery.last_diagnostics[slot]["requested_area_fraction"] == 0.5
        assert np.any(active.observation.sensor(slot).payload != clean[1].observation.sensor(slot).payload)


@pytest.mark.parametrize("label", ["F5-s5", "F7-s5"])
def test_fixed_onset_preserves_contact_gates(
    label: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, inputs, clean, rest = inputs_and_contract()
    manifest = materialize_noise_contract(json.loads(NEW.read_text()), **inputs)[label]
    calls: list[tuple[int, str]] = []

    def record_transform(self, payload, slot, index, time_s, phase):
        calls.append((index, slot))
        return payload

    monkeypatch.setattr(OpticalDelivery, "_transform", record_transform)
    delivery = OpticalDelivery(manifest, rest)
    for source in clean:
        delivery.deliver(source)
    assert calls == [
        (index, slot)
        for index in range(3, len(clean) - 8)
        for slot in manifest.sensor_slots
    ]
