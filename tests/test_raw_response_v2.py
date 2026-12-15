"""Raw RGB response variants, independent equations and frozen older contracts."""

import json
from dataclasses import replace
from pathlib import Path

import numpy as np
import pytest
from test_challenge_contract_v7 import make

from robotactile.kernel.contracts import array_sha256, build_evaluation_record
from robotactile.kernel.manifests import FaultManifest
from robotactile.kernel.optical.delivery import OpticalDelivery
from robotactile.kernel.optical.dynamics import dynamic_surface_mask
from robotactile.kernel.optical.fields import marker_mask
from robotactile.kernel.optical.validation import measure_optical
from robotactile.kernel.runtime import apply_fault
from robotactile.noise_contract import materialize_noise_contract

ROOT = Path(__file__).parents[1] / "examples/protocols"


def setup(length=61):
    _, _, inputs, clean, rest = make(length)
    contract = json.loads((ROOT / "mechanism_driven_v5_response_v2.json").read_text())
    return materialize_noise_contract(contract, **inputs), clean, rest, inputs


def test_only_f3_f6_change_and_roundtrip():
    current, _, _, inputs = setup(601)
    previous = materialize_noise_contract(json.loads(
        (ROOT / "mechanism_driven_v5_response_v1.json").read_text()
    ), **inputs)
    for label, manifest in current.items():
        if manifest is None:
            continue
        assert manifest.sha256 == FaultManifest.from_dict(manifest.to_dict()).sha256
        assert manifest.sha256 == manifest.reparameterized().sha256
        if label not in {"F3-s5", "F6-s5"}:
            assert manifest.to_dict() == previous[label].to_dict()
        else:
            assert manifest.sha256 != previous[label].sha256
            old = previous[label].parameters
            for key, value in old.items():
                if key not in {"marker_policy", "instance_descriptor_sha256"}:
                    assert manifest.parameters[key] == value, key


@pytest.mark.parametrize("label", ["F3-s5", "F6-s5"])
def test_independent_validation_cold_window_and_roundtrip(label):
    manifests, clean, rest, _ = setup()
    manifest = manifests[label]
    result = apply_fault(clean, manifest, rest)
    assert result.validation.passed, result.validation
    np.testing.assert_array_equal(result.records[0].observation.sensor("left").payload,
                                  clean[0].observation.sensor("left").payload)


@pytest.mark.parametrize("position", [(22, 22), (5, 5), (35, 32)])
def test_f3_raw_formula_marker_guard_and_outside_identity(position):
    manifests, _, rest, _ = setup()
    manifest = manifests["F3-s5"]
    image = rest.payload_for("left").copy()
    y, x = position
    image[y:y+2, x:x+2] = 0
    delivery = OpticalDelivery(manifest, rest)
    actual = delivery._transform(image, "left", 1, 1 / 60)
    state = delivery.last_diagnostics["left"]["state"]
    mask = dynamic_surface_mask(image.shape, state, state["area_fraction"])
    expected = np.rint(np.clip(image.astype(float) / 255
        + mask[..., None] * np.array([0.48, -0.28, 0.18]), 0, 1) * 255).astype(np.uint8)
    np.testing.assert_array_equal(actual, expected)
    np.testing.assert_array_equal(actual[~mask], image[~mask])
    if np.any(mask[y:y+2, x:x+2]):
        assert np.any(actual[y:y+2, x:x+2] != image[y:y+2, x:x+2])


def test_f6_raw_independent_memory_release_causality_reset_and_side_isolation():
    manifests, _, rest, _ = setup()
    manifest = manifests["F6-s5"]
    p = manifest.parameters
    delivery = OpticalDelivery(manifest, rest)
    raw = rest.payload_for("left").astype(float) / 255
    fast = np.zeros_like(raw)
    slow = np.zeros_like(raw)
    previous_time = -p["sample_period_s"]
    images = []
    for index in range(25):
        image = rest.payload_for("left").copy()
        if 2 <= index < 14:
            image[20:30, 20:30] = 190
            x = 20 + index % 6
            image[23:25, x:x+2] = 0
        images.append(image)
    outputs = []
    for index, image in enumerate(images):
        now = index * p["sample_period_s"]
        actual = delivery._transform(image, "left", index, now)
        state = delivery.last_diagnostics["left"]["state"]
        residual = image.astype(float) / 255 - raw
        dt = now - previous_time
        loading = np.linalg.norm(residual, axis=-1, keepdims=True) > np.linalg.norm(fast, axis=-1, keepdims=True)
        decay = np.exp(-dt / np.where(loading, state["buildup_tau_s"], state["recovery_tau_s"]))
        fast = decay * fast + (1 - decay) * residual
        loading = np.linalg.norm(residual, axis=-1, keepdims=True) > np.linalg.norm(slow, axis=-1, keepdims=True)
        decay = np.exp(-dt / np.where(loading, p["buildup_tau_s"], p["dynamics"]["slow_recovery_tau_s"]))
        slow = decay * slow + (1 - decay) * residual
        share = p["dynamics"]["slow_history_fraction"]
        memory = (1 - share) * fast + share * slow
        mix = state["history_mix"]
        expected = np.rint(np.clip(raw + (1 - mix) * residual + mix * memory, 0, 1) * 255).astype(np.uint8)
        np.testing.assert_array_equal(actual, expected)
        right = rest.payload_for("right")
        np.testing.assert_array_equal(delivery._transform(right, "right", index, now), right)
        previous_time = now
        outputs.append(actual)
    assert np.any(outputs[14] != images[14])
    replay = OpticalDelivery(manifest, rest)
    for index in range(12):
        np.testing.assert_array_equal(replay._transform(images[index], "left", index, index * p["sample_period_s"]), outputs[index])
    reset = OpticalDelivery(manifest, rest)
    np.testing.assert_array_equal(reset._transform(images[0], "left", 0, 0), images[0])
    # Duplicate timestamp does not ingest a new current marker into memory.
    before = replay._memory["left"][1].copy()
    replay._transform(images[0], "left", 11, 11 * p["sample_period_s"])
    np.testing.assert_array_equal(before, replay._memory["left"][1])


def test_f6_window_preserves_identity_and_prewarms_history():
    manifests, clean, rest, _ = setup()
    doc = manifests["F6-s5"].to_dict()
    doc.update(start_index=12, stop_index=25)
    # Rebuild registered parameters for the newly explicit test window.
    doc["parameters"] = {key: doc["parameters"][key] for key in (
        "sample_period_s", "rest_reference_sha256", "dynamic_profile", "clock_basis"
    )}
    manifest = FaultManifest.from_dict(doc)
    warmed = OpticalDelivery(manifest, rest)
    outputs = [warmed.deliver(record) for record in clean]
    for index in list(range(12)) + list(range(25, len(clean))):
        for slot in manifest.sensor_slots:
            np.testing.assert_array_equal(outputs[index].observation.sensor(slot).payload,
                                          clean[index].observation.sensor(slot).payload)
    cold = OpticalDelivery(manifest, rest).deliver(clean[12])
    assert np.any(cold.observation.sensor("left").payload != outputs[12].observation.sensor("left").payload)


def test_new_registry_rejects_other_operator_and_level():
    manifests, _, _, _ = setup()
    for key, value in (("severity_level", 3), ("operator_id", "F2_spatial_sensitivity_loss")):
        doc = manifests["F6-s5"].to_dict()
        doc[key] = value
        with pytest.raises((ValueError, KeyError)):
            FaultManifest.from_dict(doc)


@pytest.mark.parametrize("label", ["F3-s5", "F6-s5"])
def test_independent_validator_rejects_current_marker_restoration(label):
    manifests, clean, rest, _ = setup()
    manifest = manifests[label]
    marked = []
    for index, record in enumerate(clean):
        sensors, provenance = [], []
        for slot in manifest.sensor_slots:
            image = record.observation.sensor(slot).payload.copy()
            if 3 <= index < 30:
                x = 21 + index % 5
                image[23:25, x:x+2] = 0
            sensors.append(replace(record.observation.sensor(slot), payload=image))
            provenance.append(replace(record.provenance_for(slot), payload_sha256=array_sha256(image)))
        marked.append(build_evaluation_record(replace(record.observation, tactile=tuple(sensors)), tuple(provenance)))
    result = apply_fault(marked, manifest, rest)
    assert result.validation.passed, result.validation
    corrupted = []
    for source, record in zip(marked, result.records, strict=True):
        sensors = []
        for sensor in record.observation.tactile:
            image = sensor.payload.copy()
            raw = source.observation.sensor(sensor.slot_id).payload
            mask = marker_mask(raw, manifest.parameters["optical"])
            image[mask] = raw[mask]
            sensors.append(replace(sensor, payload=image))
        corrupted.append(replace(record, observation=replace(record.observation, tactile=tuple(sensors))))
    assert not measure_optical(marked, corrupted, manifest, rest)[0]
