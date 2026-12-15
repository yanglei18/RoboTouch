"""Explicit F4 boundary motion preserves every other frozen condition."""

import json
from dataclasses import replace
from pathlib import Path

import numpy as np
import pytest
from test_enhanced_contract_v5 import inputs_and_contract

from robotactile.kernel.constants import F4_AREA_REGISTRY_ID
from robotactile.kernel.contracts import build_evaluation_record
from robotactile.kernel.manifests import FaultManifest
from robotactile.kernel.optical.delivery import OpticalDelivery
from robotactile.kernel.optical.f4_area import requested_area
from robotactile.kernel.optical.stress_templates import ranked_spatial_mask
from robotactile.kernel.optical.validation import measure_optical
from robotactile.kernel.runtime import apply_fault
from robotactile.kernel.severity import severity_value
from robotactile.noise_contract import materialize_noise_contract

PROTOCOLS = Path(__file__).parents[1] / "examples/protocols"
OLD = PROTOCOLS / "mechanism_driven_v3_f3_pronounced_f4_70_a2_60.json"
NEW = PROTOCOLS / "mechanism_driven_v3_f3_pronounced_f4_dynamic50_80_a2_60.json"


def fixture(length=104):
    _, inputs, clean, rest = inputs_and_contract(length)
    contract = json.loads(NEW.read_text())
    return materialize_noise_contract(contract, **inputs)["F4-s5"], clean, rest


def test_other13_exact_hashes_and_roundtrip():
    _, inputs, _, _ = inputs_and_contract(293)
    old = materialize_noise_contract(json.loads(OLD.read_text()), **inputs)
    new = materialize_noise_contract(json.loads(NEW.read_text()), **inputs)
    for label in old:
        if label != "F4-s5":
            assert old[label] == new[label]
            if old[label] is not None:
                assert old[label].sha256 == new[label].sha256
    manifest = new["F4-s5"]
    assert FaultManifest.from_dict(manifest.to_dict()).sha256 == manifest.sha256
    assert manifest.reparameterized().sha256 == manifest.sha256
    assert manifest.parameters["f4_area_dynamics"]["min_area_fraction"] == .5
    assert "dynamic_profile" not in manifest.parameters
    for key, value in (("f4_area_profile", "wrong"), ("occluded_area_fraction", .7), ("f4_area_dynamics", {})):
        doc = manifest.to_dict()
        doc["parameters"][key] = value
        with pytest.raises(ValueError):
            FaultManifest.from_dict(doc)


@pytest.mark.parametrize("mutation", ["missing", "wrong_registry", "wrong_operator", "v4"])
def test_unsupported_combinations(mutation):
    _, inputs, _, _ = inputs_and_contract()
    contract = json.loads(NEW.read_text())
    condition = next(c for c in contract["live_conditions"] if c["label"] == "F4-s5")
    if mutation == "missing":
        condition.pop("f4_area_profile")
    elif mutation == "wrong_registry":
        condition.update(registry="mechanism_driven_f4_70_a2_60_v1", dose=.7)
    elif mutation == "wrong_operator":
        condition.update(operator="A2_frame_erasure", registry="mechanism_driven_f4_70_a2_60_v1", dose=.6)
    else:
        contract.update(schema="robotactile_shared_noise_contract_v4", formal_profile="mechanism_driven_v2")
    with pytest.raises(ValueError):
        materialize_noise_contract(contract, **inputs)
    for level in (1, 2, 3, 4):
        with pytest.raises(ValueError):
            severity_value("F4_local_nonresponsive_patch", level, registry_id=F4_AREA_REGISTRY_ID)
    with pytest.raises(KeyError):
        severity_value("A2_frame_erasure", 5, registry_id=F4_AREA_REGISTRY_ID)


def test_delivery_pixels_core_diagnostics_and_independent_validator():
    manifest, clean, rest = fixture()
    engine = OpticalDelivery(manifest, None)
    records = []
    trajectories = {s: [] for s in manifest.sensor_slots}
    core = ranked_spatial_mask((48, 48, 3), (.5, .5), .5)
    for source in clean:
        output = engine.deliver(source)
        records.append(output)
        if not manifest.active(source.observation.step_index):
            continue
        for slot in manifest.sensor_slots:
            diag = engine.last_diagnostics[slot]
            area = diag["requested_area_fraction"]
            trajectories[slot].append(area)
            expected_mask = ranked_spatial_mask((48, 48, 3), (.5, .5), area)
            payload = output.observation.sensor(slot).payload
            assert .5 <= area <= .8
            assert diag["mask_pixels"] == round(area * 48 * 48)
            assert diag["actual_area_fraction"] == diag["mask_pixels"] / (48 * 48)
            assert np.all(payload[core] == 0)
            assert np.all(payload[expected_mask] == 0)
            np.testing.assert_array_equal(payload[~expected_mask], source.observation.sensor(slot).payload[~expected_mask])
    for values in trajectories.values():
        assert min(values) == .5 and max(values) == .8
        assert len(set(values)) > 30
    assert trajectories["left"] != trajectories["right"]
    matched, _, _, metrics, _ = measure_optical(clean, records, manifest, rest)
    assert matched
    assert "requested_occluded_area_fraction" not in metrics
    assert metrics["requested_minimum_area_fraction"] == .5
    assert metrics["requested_maximum_area_fraction"] == .8
    values = trajectories["left"] + trajectories["right"]
    rasterized = [round(v * 48 * 48) / (48 * 48) for v in values]
    assert metrics["sampled_area_count"] == len(values)
    for name, samples in (("sampled_requested_area_fraction", values), ("sampled_rasterized_area_fraction", rasterized)):
        assert metrics[f"{name}_min"] == min(samples)
        assert metrics[f"{name}_max"] == max(samples)
        assert metrics[f"{name}_mean"] == pytest.approx(np.mean(samples))
    _, inputs, _, _ = inputs_and_contract(len(clean))
    old = materialize_noise_contract(json.loads(OLD.read_text()), **inputs)["F4-s5"]
    wrong = apply_fault(clean, old, rest)
    assert measure_optical(clean, wrong.records, old, rest)[3]["requested_occluded_area_fraction"] == .7
    assert not measure_optical(clean, wrong.records, manifest, rest)[0]


def shifted_time(record, source_time):
    observation = replace(record.observation, tactile=tuple(
        replace(s, delivery_time_s=max(s.delivery_time_s, source_time))
        for s in record.observation.tactile
    ))
    return build_evaluation_record(observation, tuple(replace(p, source_time_s=source_time) for p in record.provenance))


def test_duplicate_backwards_reset_seed_and_horizon_prefix():
    manifest, clean, _ = fixture()
    engine = OpticalDelivery(manifest, None)
    engine.deliver(clean[5])
    advanced = shifted_time(clean[6], 1.5)
    first = engine.deliver(advanced)
    diag = engine.last_diagnostics
    second = engine.deliver(shifted_time(clean[7], 1.5))
    assert engine.last_diagnostics == diag
    for slot in manifest.sensor_slots:
        assert np.array_equal(first.observation.sensor(slot).payload == 0, second.observation.sensor(slot).payload == 0)
    with pytest.raises(ValueError, match="backwards"):
        engine.deliver(shifted_time(clean[8], 1.4))
    reset = OpticalDelivery(manifest, None)
    reset.deliver(advanced)
    assert reset.last_diagnostics["left"]["requested_area_fraction"] == .5
    longer, _, _ = fixture(130)
    fresh, extended = OpticalDelivery(manifest, None), OpticalDelivery(longer, None)
    for record in clean:
        a, b = fresh.deliver(record), extended.deliver(record)
        for slot in manifest.sensor_slots:
            np.testing.assert_array_equal(a.observation.sensor(slot).payload, b.observation.sensor(slot).payload)
        assert fresh.last_diagnostics == extended.last_diagnostics
    times = np.linspace(0, 4.8, 101)
    path = [requested_area(17, "left", float(t)) for t in times]
    assert path == [requested_area(17, "left", float(t)) for t in times]
    assert path != [requested_area(18, "left", float(t)) for t in times]
