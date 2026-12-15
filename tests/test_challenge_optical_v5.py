"""V5 optical behavior: causal contact motion and bounded spatial support."""

import numpy as np
import pytest
from test_contact_dynamics import manifest_for
from test_dynamic_noise import optical_fixture
from test_physical_optical_v3 import fixture

from robotactile.kernel.contracts import ContactPhase
from robotactile.kernel.manifests import FaultManifest
from robotactile.kernel.optical import validation
from robotactile.kernel.optical.contact_dynamics import ContactDynamics
from robotactile.kernel.optical.delivery import OpticalDelivery
from robotactile.kernel.optical.dynamics import (
    CHALLENGE_DYNAMIC_PROFILE,
    dynamic_contact_warp,
    dynamic_patch_weight,
    dynamic_surface_mask,
    realization,
)
from robotactile.kernel.runtime import apply_fault


def challenge_manifest(code="F3"):
    _, rest = optical_fixture()
    doc = manifest_for(code, rest).to_dict()
    original = doc["parameters"]
    doc["parameters"] = dict(
        sample_period_s=0.05,
        rest_reference_sha256=rest.sha256,
        dynamic_profile=CHALLENGE_DYNAMIC_PROFILE,
    )
    if code == "F3":
        doc["parameters"].update(
            f3_intensity_variant="attached_boundary_v3",
            spatial_calibration=original["spatial_calibration"],
        )
    else:
        doc["severity_registry"] = "optical_decision_stress_v1"
    return FaultManifest.from_dict(doc)


@pytest.mark.parametrize("code", ["F1", "F2", "F3", "F5", "F6"])
def test_roundtrip_and_independent_delivery(code):
    clean, rest = optical_fixture()
    manifest = challenge_manifest(code)
    assert FaultManifest.from_dict(manifest.to_dict()).sha256 == manifest.sha256
    result = apply_fault(clean, manifest, rest)
    assert result.validation.passed, result.validation


def test_gain_bounds_offset_and_independent_timing():
    manifest = challenge_manifest("F1")
    baseline = np.array(manifest.parameters["target_gain_rgb"])
    for elapsed in np.linspace(0, 30, 301):
        state = realization(manifest, "left", float(elapsed))
        expected = validation._response_reference(manifest, "left", float(elapsed))
        np.testing.assert_allclose(
            state["target_gain_rgb"], expected["target_gain_rgb"]
        )
        multiplier = np.array(state["target_gain_rgb"]) / baseline
        assert np.all((multiplier >= 0.42 - 1e-12) & (multiplier <= 1 + 1e-12))
        assert state["target_offset_rgb"] == list(
            manifest.parameters["target_offset_rgb"]
        )


def test_tangent_motion_stop_and_independent_geometry(monkeypatch):
    base, support, field = fixture()
    manifest, driver, previous = challenge_manifest(), ContactDynamics(), {}
    monkeypatch.setattr(
        validation, "optical_field_support", lambda payload, _: (payload, None, support)
    )
    masks = []
    first_motion_time = None
    for index in range(61):
        image, time = field(index * 0.04), index * 0.025
        state, diagnostic = driver.update(
            manifest, "left", image, base, support, ContactPhase.SUSTAINED, time
        )
        if diagnostic["motion_reliable"] and first_motion_time is None:
            first_motion_time = time
        expected, previous = validation._contact_reference(
            image, base, ContactPhase.SUSTAINED, time, manifest, "left", previous
        )
        assert state["center_xy"] == [0.5, 0.5]
        assert abs(state["tangent_offset_fraction"]) <= 0.08
        assert state["tangent_offset_fraction"] == pytest.approx(
            expected["tangent_offset_fraction"]
        )
        mask = dynamic_surface_mask(base.shape, state, 0.60)
        np.testing.assert_array_equal(
            mask, validation._dynamic_mask_reference(base.shape, expected, 0.60)
        )
        masks.append(mask)
    assert state["tangent_offset_fraction"] > 0.04
    assert first_motion_time is not None and first_motion_time <= 0.15
    assert np.any(masks[-1] != masks[0])
    loaded = dict(state)
    stopped, diagnostic = driver.update(
        manifest, "left", field(2.4), base, support, ContactPhase.SUSTAINED, 1.525
    )
    assert not diagnostic["motion_reliable"]
    assert stopped["tangent_offset_fraction"] == pytest.approx(
        loaded["tangent_offset_fraction"] * np.exp(-0.025 / 0.9)
    )
    assert (
        stopped["boundary_displacement_fraction"]
        < loaded["boundary_displacement_fraction"]
    )


def test_wider_taper_interior_nofold_and_realized_pixels():
    image = np.random.default_rng(41).integers(0, 256, (96, 96, 3), dtype=np.uint8)
    state = dict(
        center_xy=[0.5, 0.5],
        aspect=1,
        angle=0.4,
        support_radius_fraction=0.48,
        displacement_fraction=0.27,
        minimum_image_side=48,
        require_interior=True,
    )
    old = dynamic_contact_warp(image, state)
    wider = dict(state, radial_taper_exponent=1.5, radial_gradient_bound=1.5)
    actual = dynamic_contact_warp(image, wider)
    expected = np.rint(validation._dynamic_warp_reference(image, wider, 48)).astype(
        np.uint8
    )
    np.testing.assert_array_equal(actual, expected)
    assert np.count_nonzero(np.any(actual != image, axis=-1)) > np.count_nonzero(
        np.any(old != image, axis=-1)
    )
    determinant_lower_bound = 1 - 1.5 * 0.27 / 0.48
    assert determinant_lower_bound == pytest.approx(0.15625)
    for bad in (
        dict(wider, support_radius_fraction=0.55),
        dict(wider, displacement_fraction=0.4),
    ):
        with pytest.raises(ValueError):
            dynamic_contact_warp(image, bad)


def test_f6_load_release_constants():
    manifest = challenge_manifest("F6")
    state = realization(manifest, "left", 0)
    assert state["buildup_tau_s"] == 0.075
    assert state["history_mix"] == 0.97
    assert state["recovery_tau_s"] == 10
    assert state["slow_recovery_tau_s"] == 20
    # Slower buildup may weaken the initial residual, but does not shorten release.
    assert 1 - np.exp(-0.05 / 0.075) < 1 - np.exp(-0.05 / 0.015)
    _, rest = optical_fixture()
    delivery = OpticalDelivery(manifest, rest)
    baseline = rest.payload_for("left")
    loaded = np.minimum(baseline.astype(int) + 30, 255).astype(np.uint8)
    first = delivery._transform(loaded, "left", 5, 0.0)
    for index in range(1, 21):
        last = delivery._transform(loaded, "left", 5 + index, index * 0.05)
    assert np.mean(last - baseline) > np.mean(first - baseline)
    released = delivery._transform(baseline, "left", 26, 1.05, ContactPhase.FREE)
    later = delivery._transform(baseline, "left", 27, 11.05, ContactPhase.FREE)
    assert np.mean(released - baseline) > np.mean(later - baseline) > 0


def test_f2_larger_fringe_preserves_baseline_core_and_releases():
    manifest = challenge_manifest("F2")
    base, support, _ = fixture()
    driver = ContactDynamics()
    for index in range(50):
        state, _ = driver.update(
            manifest,
            "left",
            base + 0.2,
            base,
            support,
            ContactPhase.SUSTAINED,
            index * 0.05,
        )
    p = manifest.parameters
    expanded = dynamic_patch_weight(base.shape, p, state)
    previous = dynamic_patch_weight(base.shape, p, dict(state, added_area_fraction=0.4))
    assert np.count_nonzero(expanded) > np.count_nonzero(previous)
    yy, xx = np.indices(base.shape[:2])
    core = np.hypot(xx - 47.5, yy - 47.5) < p["core_radius_fraction"] * 96
    np.testing.assert_array_equal(expanded[core], previous[core])
    assert state["loss_scale"] == 1
    released, _ = driver.update(
        manifest, "left", base, base, support, ContactPhase.FREE, 3.70
    )
    assert released["strength"] == pytest.approx(state["strength"] / np.e)
