"""V4 visible attached-boundary and bounded contact warp engineering surrogates."""

from dataclasses import replace

import numpy as np
import pytest
from test_contact_dynamics import manifest_for
from test_dynamic_noise import optical_fixture
from test_physical_optical_v3 import fixture

from robotactile.kernel.contracts import (
    ContactPhase,
    array_sha256,
    build_evaluation_record,
)
from robotactile.kernel.manifests import FaultManifest
from robotactile.kernel.optical import validation
from robotactile.kernel.optical.contact_dynamics import ContactDynamics
from robotactile.kernel.optical.delivery import OpticalDelivery
from robotactile.kernel.optical.dynamics import (
    VISIBLE_DYNAMIC_PROFILE,
    dynamic_contact_warp,
    dynamic_surface_mask,
)
from robotactile.kernel.optical.stress_templates import ranked_spatial_mask
from robotactile.kernel.runtime import apply_fault


def visible_manifest(code="F3", rest=None):
    if rest is None:
        _, rest = optical_fixture()
    document = manifest_for(code, rest).to_dict()
    original = document["parameters"]
    parameters = dict(
        sample_period_s=original["sample_period_s"],
        rest_reference_sha256=original["rest_reference_sha256"],
        dynamic_profile=VISIBLE_DYNAMIC_PROFILE,
    )
    document["parameters"] = parameters
    if code == "F3":
        parameters["f3_intensity_variant"] = "attached_boundary_v2"
        parameters["spatial_calibration"] = original["spatial_calibration"]
    if code == "F5":
        document["severity_registry"] = "optical_decision_stress_v1"
    return FaultManifest.from_dict(document)


@pytest.mark.parametrize("code", ["F3", "F5"])
def test_canonical_profile_roundtrip_and_parameter_tamper(code):
    manifest = visible_manifest(code)
    assert manifest.reparameterized().sha256 == manifest.sha256
    assert FaultManifest.from_dict(manifest.to_dict()).sha256 == manifest.sha256
    spec = manifest.parameters["dynamics"]
    assert spec["state_tau_s"] == (0.08 if code == "F3" else 0.12)
    assert spec["release_tau_s"] == (0.90 if code == "F3" else 0.40)
    if code == "F5":
        assert manifest.parameters["displacement_fraction"] == 0.20
        assert manifest.parameters["support_radius_fraction"] == 0.48
        assert spec["mature_peak_gain_fraction"] == 0.35
    document = manifest.to_dict()
    document["parameters"]["dynamics"]["state_tau_s"] += 0.01
    with pytest.raises(ValueError):
        FaultManifest.from_dict(document)


@pytest.mark.parametrize("code", ["F1", "F2", "F6"])
def test_visible_profile_rejects_other_optical_operators(code):
    with pytest.raises(ValueError):
        visible_manifest(code)


def test_motion_stop_reverse_release_core_and_independent_mask(monkeypatch):
    base, support, field = fixture()
    manifest, tracker, previous = visible_manifest(), ContactDynamics(), {}
    monkeypatch.setattr(
        validation, "optical_field_support", lambda payload, _: (payload, None, support)
    )
    stream = [(i * 0.025, field(i * 0.04)) for i in range(41)]
    stream += [(1 + i * 0.025, field(1.6)) for i in range(1, 37)]
    stream += [(1.9 + i * 0.025, field(1.6 - i * 0.04)) for i in range(1, 41)]
    masks, states = [], []
    for time, image in stream:
        state, diagnostic = tracker.update(
            manifest, "left", image, base, support, ContactPhase.SUSTAINED, time
        )
        expected, previous = validation._contact_reference(
            image, base, ContactPhase.SUSTAINED, time, manifest, "left", previous
        )
        np.testing.assert_allclose(
            state["boundary_displacement_fraction"],
            expected["boundary_displacement_fraction"],
            atol=1e-12,
        )
        mask = dynamic_surface_mask(base.shape, state, state["area_fraction"])
        np.testing.assert_array_equal(
            mask,
            validation._dynamic_mask_reference(
                base.shape, state, state["area_fraction"]
            ),
        )
        core = ranked_spatial_mask(
            base.shape,
            tuple(state["center_xy"]),
            state["area_fraction"],
            slope=state["baseline_slope"],
        )
        assert np.all(mask[core])
        assert np.mean(mask & ~core) <= 0.10
        assert abs(state["boundary_displacement_fraction"]) <= 0.22 + 1e-12
        if states:
            maximum_step = 0.44 * (1 - np.exp(-0.025 / 0.08))
            assert (
                abs(
                    state["boundary_displacement_fraction"]
                    - states[-1]["boundary_displacement_fraction"]
                )
                <= maximum_step + 1e-12
            )
        if 1 < time <= 1.9:
            assert not diagnostic["motion_reliable"]
        masks.append(mask)
        states.append(state)
    # An 85%-of-image toy core leaves little margin; fixed parameters must not
    # force online area growth to conceal edge clipping.
    assert np.mean(masks[40] & ~masks[0]) >= 0.025
    unconstrained = dynamic_surface_mask(base.shape, states[40], 0.60)
    smaller_core = ranked_spatial_mask(
        base.shape,
        tuple(states[40]["center_xy"]),
        0.60,
        slope=states[40]["baseline_slope"],
    )
    assert np.mean(unconstrained & ~smaller_core) >= 0.045
    assert states[76]["boundary_displacement_fraction"] == pytest.approx(
        states[40]["boundary_displacement_fraction"] / np.e
    )
    assert np.count_nonzero(masks[40] ^ masks[76]) > 0
    assert states[-1]["boundary_displacement_fraction"] < -0.20
    assert np.count_nonzero(masks[40] ^ masks[-1]) > 0


@pytest.mark.parametrize("quantized", [False, True])
def test_static_photometric_changes_never_create_lobe(quantized):
    base, support, field = fixture()
    manifest, tracker = visible_manifest(), ContactDynamics()
    for i in range(25):
        image = field() * (1 + i * 0.005) + i * 0.001
        if quantized:
            image = np.rint(image * 255) / 255
        state, diagnostic = tracker.update(
            manifest, "left", image, base, support, ContactPhase.SUSTAINED, i * 0.025
        )
        assert not diagnostic["motion_reliable"]
        assert state["boundary_displacement_fraction"] == 0


def test_duplicate_missing_driver_reset_and_full_core_degeneracy():
    base, support, field = fixture()
    manifest, tracker = visible_manifest(), ContactDynamics()
    for i in range(41):
        state, _ = tracker.update(
            manifest,
            "left",
            field(i * 0.04),
            base,
            support,
            ContactPhase.SUSTAINED,
            i * 0.025,
        )
    duplicate, _ = tracker.update(
        manifest, "left", base, base, support, ContactPhase.FREE, 1.0
    )
    assert duplicate == state
    released, diagnostic = tracker.update(
        manifest,
        "left",
        field(),
        base,
        np.zeros_like(support),
        ContactPhase.SUSTAINED,
        1.9,
    )
    assert not diagnostic["motion_reliable"]
    assert released["boundary_displacement_fraction"] == pytest.approx(
        state["boundary_displacement_fraction"] / np.e
    )
    assert np.all(dynamic_surface_mask(base.shape, state, 1.0))
    fresh, _ = ContactDynamics().update(
        manifest, "left", field(), base, support, ContactPhase.SUSTAINED, 7
    )
    assert fresh["boundary_displacement_fraction"] == 0


def test_added_area_cap_is_attached_and_reference_detects_tamper():
    base, support, field = fixture()
    manifest = visible_manifest()
    state, _ = ContactDynamics().update(
        manifest, "left", field(), base, support, ContactPhase.SUSTAINED, 0
    )
    state.update(boundary_displacement_fraction=0.22, maximum_added_area_fraction=0.01)
    mask = dynamic_surface_mask(base.shape, state, 0.30)
    core = ranked_spatial_mask(
        base.shape, tuple(state["center_xy"]), 0.30, slope=state["baseline_slope"]
    )
    assert np.count_nonzero(mask & ~core) == int(np.floor(mask.size * 0.01))
    np.testing.assert_array_equal(
        mask, validation._dynamic_mask_reference(base.shape, state, 0.30)
    )
    for column in range(mask.shape[1]):
        rows = np.flatnonzero(mask[:, column])
        if len(rows):
            assert np.all(np.diff(rows) == 1)


def moving_records():
    clean, rest = optical_fixture(length=64)
    base, _, field = fixture()
    rest = replace(
        rest,
        payloads={
            slot: np.rint(base * 255).astype(np.uint8) for slot in ("left", "right")
        },
    )
    records = []
    for i, record in enumerate(clean):
        phase = ContactPhase.SUSTAINED if i < 56 else ContactPhase.FREE
        payload = np.rint((field(min(i, 39) * 0.15) if i < 56 else base) * 255).astype(
            np.uint8
        )
        observation = replace(
            record.observation,
            tactile=tuple(
                replace(sensor, payload=payload)
                for sensor in record.observation.tactile
            ),
        )
        provenance = tuple(
            replace(p, phase=phase, payload_sha256=array_sha256(payload))
            for p in record.provenance
        )
        records.append(build_evaluation_record(observation, provenance))
    return tuple(records), rest


@pytest.mark.parametrize("code", ["F3", "F5"])
def test_uint8_delivery_independent_validation_and_clean_substitution(code):
    clean, rest = moving_records()
    manifest = visible_manifest(code, rest)
    result = apply_fault(clean, manifest, rest)
    assert result.validation.passed, result.validation
    matched, *_ = validation.measure_optical(clean, clean, manifest, rest)
    assert not matched
    if code == "F3":
        matched, _, _, metrics, _ = validation.measure_optical(
            clean, result.records, manifest, rest
        )
        assert matched
        assert metrics["maximum_added_mask_area_fraction"] > 0.025
        assert metrics["maximum_frame_mask_xor_fraction"] > 0
    session = OpticalDelivery(manifest, rest)
    session.deliver(clean[5])
    assert (
        session.last_diagnostics["left"]["evidence_tier"]
        == "rgb_optical_surrogate_not_physical_renderer"
    )


def test_f5_peak_no_fold_identity_outside_and_direction_release(monkeypatch):
    base, support, field = fixture()
    manifest, driver, previous = visible_manifest("F5"), ContactDynamics(), {}
    monkeypatch.setattr(
        validation, "optical_field_support", lambda payload, _: (payload, None, support)
    )
    y, x = np.indices(base.shape[:2])
    loaded = base + 0.20 + (field() - base)
    for i in range(50):
        state, _ = driver.update(
            manifest, "left", loaded, base, support, ContactPhase.SUSTAINED, i * 0.025
        )
        expected, previous = validation._contact_reference(
            loaded, base, ContactPhase.SUSTAINED, i * 0.025, manifest, "left", previous
        )
        assert state["displacement_fraction"] == pytest.approx(
            expected["displacement_fraction"]
        )
    assert 0.269 < state["displacement_fraction"] <= 0.27
    assert 8 * state["displacement_fraction"] / (3 * np.sqrt(3) * 0.48) < 1
    payload = np.rint(loaded * 255).astype(np.uint8)
    warped = dynamic_contact_warp(payload, state)
    outside = (x - 47.5) ** 2 + (y - 47.5) ** 2 >= (96 * 0.48) ** 2
    np.testing.assert_array_equal(warped[outside], payload[outside])
    with pytest.raises(ValueError, match="fold"):
        dynamic_contact_warp(payload, dict(state, displacement_fraction=0.32))
    released, _ = driver.update(
        manifest, "left", base, base, support, ContactPhase.FREE, 1.625
    )
    assert released["contact_maturity"] == pytest.approx(
        state["contact_maturity"] / np.e
    )


def test_f5_motion_heading_reversal_stationary_gate_and_reference(monkeypatch):
    base, support, field = fixture()
    manifest, tracker, previous = visible_manifest("F5"), ContactDynamics(), {}
    monkeypatch.setattr(
        validation, "optical_field_support", lambda payload, _: (payload, None, support)
    )
    positions = [i * 0.04 for i in range(41)] + [1.6 - i * 0.04 for i in range(1, 41)]
    reliable = []
    for i, position in enumerate(positions):
        state, diagnostic = tracker.update(
            manifest,
            "left",
            field(position),
            base,
            support,
            ContactPhase.SUSTAINED,
            i * 0.025,
        )
        expected, previous = validation._contact_reference(
            field(position),
            base,
            ContactPhase.SUSTAINED,
            i * 0.025,
            manifest,
            "left",
            previous,
        )
        assert state["angle"] == pytest.approx(expected["angle"], abs=1e-12)
        reliable.append(diagnostic["motion_reliable"])
    assert sum(reliable) > 30
    assert abs(abs(state["angle"]) - np.pi) < 0.01
    stationary, diagnostic = tracker.update(
        manifest, "left", field(0), base, support, ContactPhase.SUSTAINED, 2.025
    )
    assert not diagnostic["motion_reliable"]
    assert stationary["angle"] == state["angle"]
