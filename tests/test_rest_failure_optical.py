"""Explicit dead-core and fixed-plateau variants; historical profiles stay frozen."""

from dataclasses import replace

import numpy as np
import pytest
from test_dynamic_noise import optical_fixture

from robotactile.kernel.contracts import (
    ContactPhase,
    array_sha256,
    build_evaluation_record,
)
from robotactile.kernel.manifests import FaultManifest, Observability
from robotactile.kernel.optical.delivery import OpticalDelivery
from robotactile.kernel.optical.fields import spatial_weight
from robotactile.kernel.runtime import apply_fault
from robotactile.kernel.validators import validate_delivery


def setup(code):
    clean, rest = optical_fixture()
    params = dict(sample_period_s=0.05, rest_reference_sha256=rest.sha256)
    if code == "F2":
        params["dynamic_profile"] = "mechanism_driven_v5"
    manifest = FaultManifest(
        {"F2": "F2_spatial_sensitivity_loss", "F7": "F7_high_load_saturation"}[code],
        5,
        17,
        1,
        44,
        ("left", "right"),
        Observability.BLIND,
        params,
        severity_registry="optical_rest_failure_v1",
    )
    return clean, rest, manifest


@pytest.mark.parametrize("code", ["F2", "F7"])
def test_roundtrip_independent_validation_and_cold_frame(code):
    clean, rest, manifest = setup(code)
    assert FaultManifest.from_dict(manifest.to_dict()).sha256 == manifest.sha256
    assert manifest.reparameterized().sha256 == manifest.sha256
    result = apply_fault(clean, manifest, rest)
    assert result.validation.passed, result.validation
    np.testing.assert_array_equal(
        result.records[0].observation.sensor("left").payload,
        clean[0].observation.sensor("left").payload,
    )
    key = "core_retained_gain" if code == "F2" else "plateau_headroom_fraction"
    doc = manifest.to_dict()
    doc["parameters"][key] += 0.01
    with pytest.raises(ValueError):
        FaultManifest.from_dict(doc)


def test_f2_raw_core_markers_outer_identity_and_continuity():
    _, rest, manifest = setup("F2")
    baseline = rest.payload_for("left")
    payload = np.minimum(baseline.astype(int) + 50, 255).astype(np.uint8)
    payload[23:25, 23:25] = 0
    delivery = OpticalDelivery(manifest, rest)
    actual = delivery._transform(payload, "left", 1, 0.05)
    weight = spatial_weight(payload.shape, manifest.parameters, dead_patch=False)
    np.testing.assert_array_equal(actual[weight == 1], baseline[weight == 1])
    np.testing.assert_array_equal(actual[weight == 0], payload[weight == 0])
    assert np.any(actual[23:25, 23:25] != payload[23:25, 23:25])
    # First state has zero dynamic fringe; smooth core-to-edge whole RGB taper.
    expected = np.rint(
        baseline.astype(float)
        + (1 - weight[..., None]) * (payload.astype(float) - baseline)
    ).astype(np.uint8)
    np.testing.assert_array_equal(actual, expected)
    x = np.linspace(0, 1, 10001)
    taper = (1 + np.cos(np.pi * x)) / 2
    assert taper[0] == 1 and taper[-1] == 0 and np.max(abs(np.diff(taper))) < 0.00016


def test_f7_fixed_plateau_different_chroma_marker_and_slot_reference():
    _, rest, manifest = setup("F7")
    rest = replace(
        rest,
        payloads={
            "left": rest.payload_for("left"),
            "right": np.full((48, 48, 3), 150, np.uint8),
        },
    )
    doc = manifest.to_dict()
    doc["parameters"] = dict(sample_period_s=0.05, rest_reference_sha256=rest.sha256)
    manifest = FaultManifest.from_dict(doc)
    delivery = OpticalDelivery(manifest, rest)
    for slot in ("left", "right"):
        baseline = rest.payload_for(slot)
        expected = np.rint(
            baseline.astype(float) + 0.15 * (255 - baseline.astype(float))
        ).astype(np.uint8)
        for delta in ([40, 0, 0], [0, 0, 40]):
            image = np.minimum(baseline.astype(int) + delta, 255).astype(np.uint8)
            image[23:25, 23:25] = 0
            actual = delivery._transform(image, slot, 1, 0.05)
            np.testing.assert_array_equal(actual, expected)
        np.testing.assert_array_equal(
            delivery._transform(baseline, slot, 1, 0.05), baseline
        )


def test_f7_unsupported_marker_center_preserved_without_load_inference():
    _, rest, manifest = setup("F7")
    image = np.zeros((48, 48, 3), np.uint8)
    delivery = OpticalDelivery(manifest, rest)
    actual = delivery._transform(image, "left", 1, 0.05)
    np.testing.assert_array_equal(actual, image)
    assert delivery.last_diagnostics["left"]["unsupported_preserved_pixels"] == 48 * 48


def test_f7_no_contact_identity_and_marker_independent_validation():
    clean, rest, manifest = setup("F7")
    records = []
    for record in clean:
        sensors, provenance = [], []
        for slot in ("left", "right"):
            image = np.minimum(rest.payload_for(slot).astype(int) + 30, 255).astype(
                np.uint8
            )
            image[23:25, 23:25] = 0
            sensors.append(replace(record.observation.sensor(slot), payload=image))
            provenance.append(
                replace(record.provenance_for(slot), payload_sha256=array_sha256(image))
            )
        records.append(
            build_evaluation_record(
                replace(record.observation, tactile=tuple(sensors)), tuple(provenance)
            )
        )
    result = apply_fault(tuple(records), manifest, rest)
    assert result.validation.passed, result.validation
    for source, actual in zip(records, result.records, strict=True):
        if source.provenance_for("left").phase == ContactPhase.FREE:
            np.testing.assert_array_equal(
                source.observation.sensor("left").payload,
                actual.observation.sensor("left").payload,
            )


def test_registry_rejects_unrelated_operator_and_level():
    _, _, manifest = setup("F7")
    for key, value in (
        ("severity_level", 3),
        ("operator_id", "F1_global_response_drift"),
    ):
        doc = manifest.to_dict()
        doc[key] = value
        with pytest.raises((ValueError, KeyError)):
            FaultManifest.from_dict(doc)


def test_f7_transition_and_low_response_exact_raw_identity(monkeypatch):
    _, rest, manifest = setup("F7")
    delivery = OpticalDelivery(manifest, rest)
    base = delivery._baseline("left")
    payload = rest.payload_for("left").copy()
    payload[23:25, 23:25] = 0
    supported = np.ones(payload.shape[:2], dtype=bool)
    from robotactile.kernel.optical import delivery as module

    for amplitude, blend in ((0.001, 0.0), (0.003, 0.5), (0.005, 1.0)):
        field = base.copy()
        field[..., 0] += amplitude
        monkeypatch.setattr(
            module,
            "optical_field_support",
            lambda *_, field=field: (field, ~supported, supported),
        )
        actual = delivery._transform(payload, "left", 1, 0.05)
        raw = rest.payload_for("left").astype(float) / 255
        endpoint = raw + 0.15 * (1 - raw)
        expected = np.rint(
            (payload.astype(float) / 255 * (1 - blend) + endpoint * blend) * 255
        ).astype(np.uint8)
        np.testing.assert_allclose(actual.astype(int), expected.astype(int), atol=1)
        if blend == 0:
            np.testing.assert_array_equal(actual, payload)


@pytest.mark.parametrize("code", ["F2", "F7"])
def test_independent_validator_rejects_current_rgb_leak_into_fixed_region(code):
    clean, rest, manifest = setup(code)
    result = apply_fault(clean, manifest, rest)
    altered = list(result.records)
    for index, record in enumerate(altered):
        if index == 0 or record.provenance_for("left").phase not in {
            ContactPhase.ONSET, ContactPhase.SUSTAINED
        }:
            continue
        image = record.observation.sensor("left").payload.copy()
        before = image[24, 24].copy()
        image[24, 24] = [0, 0, 0] if np.any(before) else [255, 255, 255]
        sensors = tuple(
            replace(sensor, payload=image) if sensor.slot_id == "left" else sensor
            for sensor in record.observation.tactile
        )
        provenance = tuple(
            replace(p, payload_sha256=array_sha256(image)) if p.slot_id == "left" else p
            for p in record.provenance
        )
        altered[index] = build_evaluation_record(
            replace(record.observation, tactile=sensors), provenance,
            clean_record_sha256=record.clean_record_sha256,
        )
        break
    else:
        raise AssertionError("fixture has no contact frame")
    report = validate_delivery(clean, altered, manifest, rest_references=rest)
    assert not report.passed
    assert "CLEAN_REFERENCE_MISMATCH" not in report.failure_codes
    assert "FIXED_RESPONSE_IDENTITY_MISMATCH" in report.failure_codes
