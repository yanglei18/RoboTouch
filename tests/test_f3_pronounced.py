"""Explicit F3-only RGB surrogate revision; historical contracts stay frozen."""

import json
from pathlib import Path

import numpy as np
import pytest
from test_dynamic_noise import optical_fixture
from test_enhanced_contract_v5 import inputs_and_contract
from test_physical_optical_v3 import fixture, v3_manifest

from robotactile.kernel.contracts import ContactPhase
from robotactile.kernel.manifests import FaultManifest
from robotactile.kernel.optical import validation
from robotactile.kernel.optical.contact_dynamics import ContactDynamics
from robotactile.kernel.optical.dynamics import dynamic_surface_mask
from robotactile.kernel.optical.stress_templates import ranked_spatial_mask
from robotactile.kernel.runtime import apply_fault
from robotactile.noise_contract import materialize_noise_contract

VARIANT = "pronounced_boundary_v1"
TEMPLATE = (
    Path(__file__).parents[1]
    / "examples/protocols/mechanism_driven_v3_f3_pronounced.json"
)


def pronounced_manifest() -> FaultManifest:
    document = v3_manifest().to_dict()
    parameters = document["parameters"]
    parameters.pop("dynamics")
    parameters.pop("instance_descriptor_sha256")
    parameters["f3_intensity_variant"] = VARIANT
    return FaultManifest.from_dict(document)


def test_explicit_template_preserves_other13_and_historical_f3_hash():
    contract, inputs, _, _ = inputs_and_contract(32)
    original = materialize_noise_contract(contract, **inputs)
    revised = materialize_noise_contract(json.loads(TEMPLATE.read_text()), **inputs)
    assert set(original) == set(revised)
    assert original["F3-s5"].sha256 == (
        "7434108246d4b37798d3b5bb3c4f4006f927469ea103db99dab3982093f363f5"
    )
    for label, historical in original.items():
        if historical is None:
            assert revised[label] is None
        elif label != "F3-s5":
            assert revised[label].sha256 == historical.sha256
    manifest = revised["F3-s5"]
    assert manifest.sha256 != original["F3-s5"].sha256
    assert manifest.parameters["f3_intensity_variant"] == VARIANT
    assert FaultManifest.from_dict(manifest.to_dict()).sha256 == manifest.sha256
    assert manifest.reparameterized().sha256 == manifest.sha256
    assert manifest.start_index == original["F3-s5"].start_index == 5
    assert manifest.parameters["spatial_calibration"] == original["F3-s5"].parameters[
        "spatial_calibration"
    ]


def test_declared_strength_is_canonical_and_cannot_be_tampered():
    manifest = pronounced_manifest()
    spec = manifest.parameters["dynamics"]
    assert spec["maximum_drag_bend_fraction"] == 0.18
    assert spec["state_tau_s"] == 0.12
    assert spec["release_tau_s"] == 0.6
    assert FaultManifest.from_dict(manifest.to_dict()).sha256 == manifest.sha256
    assert manifest.reparameterized().sha256 == manifest.sha256
    for key in ("maximum_drag_bend_fraction", "state_tau_s", "release_tau_s"):
        document = manifest.to_dict()
        document["parameters"]["dynamics"][key] += 0.01
        with pytest.raises(ValueError):
            FaultManifest.from_dict(document)


@pytest.mark.parametrize(
    "code,profile,variant",
    [
        ("F2", "mechanism_driven_v3", VARIANT),
        ("F5", "mechanism_driven_v3", VARIANT),
        ("F3", "mechanism_driven_v2", VARIANT),
        ("F3", "mechanism_driven_v1", VARIANT),
        ("F3", None, VARIANT),
        ("F3", "mechanism_driven_v3", "unknown"),
    ],
)
def test_variant_rejects_unregistered_operator_profile_or_value(code, profile, variant):
    document = v3_manifest(code).to_dict()
    parameters = document["parameters"]
    parameters.pop("dynamics")
    parameters.pop("instance_descriptor_sha256")
    if profile is None:
        parameters.pop("dynamic_profile")
    else:
        parameters["dynamic_profile"] = profile
    parameters["f3_intensity_variant"] = variant
    with pytest.raises(ValueError):
        FaultManifest.from_dict(document)


def test_independent_delivery_and_clean_substitution_rejection():
    clean, rest = optical_fixture()
    manifest = pronounced_manifest()
    result = apply_fault(clean, manifest, rest)
    assert result.validation.passed, result.validation
    matched, *_ = validation.measure_optical(clean, clean, manifest, rest)
    assert not matched


def test_motion_stop_reverse_visible_boundary_and_independent_reference(monkeypatch):
    base, support, field = fixture()
    manifest, tracker, historical = pronounced_manifest(), ContactDynamics(), ContactDynamics()
    previous = {}
    monkeypatch.setattr(
        validation, "optical_field_support", lambda payload, _: (payload, None, support)
    )
    stream = [(i * 0.025, field(i * 0.04)) for i in range(41)]
    stream += [(1 + i * 0.025, field(1.6)) for i in range(1, 41)]
    stream += [(2 + i * 0.025, field(1.6 - i * 0.04)) for i in range(1, 41)]
    states, masks, old_masks = [], [], []
    old_manifest = v3_manifest()
    for time, image in stream:
        state, diagnostic = tracker.update(
            manifest, "left", image, base, support, ContactPhase.SUSTAINED, time
        )
        expected, previous = validation._contact_reference(
            image, base, ContactPhase.SUSTAINED, time, manifest, "left", previous
        )
        old_state, _ = historical.update(
            old_manifest, "left", image, base, support, ContactPhase.SUSTAINED, time
        )
        assert state["maximum_drag_bend_fraction"] == 0.18
        np.testing.assert_allclose(state["bend"], expected["bend"], atol=1e-12)
        mask = dynamic_surface_mask(base.shape, state, state["area_fraction"])
        reference = validation._dynamic_mask_reference(
            base.shape, expected, expected["area_fraction"]
        )
        # Independent motion fits differ at floating-point epsilon. On a
        # symmetric ranked band that can swap the last tied boundary pixels.
        assert np.count_nonzero(mask ^ reference) <= 0.001 * mask.size
        np.testing.assert_array_equal(
            mask,
            validation._dynamic_mask_reference(base.shape, state, state["area_fraction"]),
        )
        core = ranked_spatial_mask(
            base.shape, tuple(state["center_xy"]), state["area_fraction"],
            slope=state["baseline_slope"],
        )
        assert np.all(mask[core])
        assert not np.all(mask)
        assert sum(abs(value) for value in state["bend"]) <= 0.18 + 1e-12
        if 1 < time <= 2:
            assert not diagnostic["motion_reliable"]
        states.append(state)
        masks.append(mask)
        old_masks.append(dynamic_surface_mask(base.shape, old_state, old_state["area_fraction"]))
    assert states[40]["bend"][0] > 0.15
    assert states[-1]["bend"][0] < -0.15
    assert states[80]["bend"][0] == pytest.approx(
        states[40]["bend"][0] * np.exp(-1 / 0.6)
    )
    added = np.count_nonzero(masks[40] & ~masks[0])
    old_added = np.count_nonzero(old_masks[40] & ~old_masks[0])
    assert added > old_added > 0
    assert np.count_nonzero(masks[40] ^ masks[80]) > 0
    assert np.count_nonzero(masks[40] ^ masks[-1]) > 0


@pytest.mark.parametrize("quantized", [False, True])
def test_stationary_global_photometry_cannot_create_boundary_motion(quantized):
    base, support, field = fixture()
    manifest, tracker = pronounced_manifest(), ContactDynamics()
    for i in range(25):
        image = field() * (1 + i * 0.005) + i * 0.001
        if quantized:
            image = np.rint(image * 255) / 255
        state, diagnostic = tracker.update(
            manifest, "left", image, base, support, ContactPhase.SUSTAINED, i * 0.025
        )
        assert not diagnostic["motion_reliable"]
        assert state["bend"] == [0, 0]


def test_duplicate_clock_freezes_geometry_and_missing_driver_releases():
    base, support, field = fixture()
    manifest, tracker = pronounced_manifest(), ContactDynamics()
    for i in range(41):
        state, _ = tracker.update(
            manifest, "left", field(i * 0.04), base, support,
            ContactPhase.SUSTAINED, i * 0.025,
        )
    duplicate, _ = tracker.update(
        manifest, "left", base, base, support, ContactPhase.FREE, 1.0
    )
    assert duplicate == state
    released, _ = tracker.update(
        manifest, "left", base, base, support, ContactPhase.FREE, 1.6
    )
    np.testing.assert_allclose(released["bend"], np.asarray(state["bend"]) / np.e)
    assert not tracker.previous["left"]["motion_history"]
    fresh, _ = ContactDynamics().update(
        manifest, "left", field(), base, support, ContactPhase.SUSTAINED, 7.0
    )
    assert fresh["bend"] == [0, 0]
