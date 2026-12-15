"""V3 causal RGB surrogate regression; these are not physical calibration results."""

import numpy as np
import pytest
from test_contact_dynamics import OPS, manifest_for
from test_dynamic_noise import optical_fixture

from robotactile.kernel.contracts import ContactPhase
from robotactile.kernel.manifests import FaultManifest
from robotactile.kernel.optical import validation
from robotactile.kernel.optical.contact_dynamics import (
    ContactDynamics,
    _translation_scores,
)
from robotactile.kernel.optical.dynamics import ENHANCED_DYNAMIC_PROFILE
from robotactile.kernel.optical.validation import measure_optical
from robotactile.kernel.runtime import apply_fault


def v3_manifest(code="F3"):
    _, rest = optical_fixture()
    doc = manifest_for(code, rest).to_dict()
    doc["parameters"]["dynamic_profile"] = ENHANCED_DYNAMIC_PROFILE
    doc["parameters"].pop("dynamics")
    doc["parameters"].pop("instance_descriptor_sha256")
    return FaultManifest.from_dict(doc)


def fixture():
    base = np.full((96, 96, 3), 0.4)
    y, x = np.indices(base.shape[:2])

    def field(shift=0.0, gain=1.0):
        bump = 0.22 * gain * np.exp(-((x - 47 - shift) ** 2 + (y - 47) ** 2) / 18)
        return base + bump[..., None]

    return base, np.ones(base.shape[:2], bool), field


def test_subpixel_slow_motion_window_stop_reverse_and_release():
    manifest = v3_manifest()
    base, support, field = fixture()
    driver = ContactDynamics()
    reliable = 0
    for i in range(41):
        state, diag = driver.update(
            manifest,
            "left",
            field(i * 0.04),
            base,
            support,
            ContactPhase.SUSTAINED,
            i * 0.025,
        )
        reliable += diag["motion_reliable"]
    assert reliable > 15
    assert 0.02 < state["bend"][0] <= 0.075
    loaded = state["bend"][0]
    stopped, diag = driver.update(
        manifest, "left", field(1.6), base, support, ContactPhase.SUSTAINED, 1.025
    )
    assert not diag["motion_reliable"]
    assert stopped["bend"][0] == pytest.approx(loaded * np.exp(-0.025 / 0.4))
    for i in range(1, 15):
        _, diag = driver.update(
            manifest,
            "left",
            field(1.6 - i * 0.04),
            base,
            support,
            ContactPhase.SUSTAINED,
            1.025 + i * 0.025,
        )
        if diag["motion_reliable"]:
            assert diag["motion_xy"][0] < 0
    assert diag["motion_reliable"]
    assert len(driver.previous["left"]["motion_history"]) <= 32


@pytest.mark.parametrize("kind", ["constant", "brightness", "noise"])
def test_stationary_brightness_and_uncorrelated_noise_cannot_steer(kind):
    base, support, field = fixture()
    driver, manifest = ContactDynamics(), v3_manifest()
    rng = np.random.default_rng(12)
    for i in range(25):
        image = field(gain=1 + i * 0.01 if kind == "brightness" else 1)
        if kind == "noise":
            image = base + rng.uniform(0, 0.2, base.shape)
        state, diag = driver.update(
            manifest, "left", image, base, support, ContactPhase.SUSTAINED, i * 0.025
        )
        assert not diag["motion_reliable"]
        assert state["bend"] == [0, 0]


def test_clock_duplicates_driver_loss_reset_and_bounded_memory():
    base, support, field = fixture()
    manifest, driver = v3_manifest(), ContactDynamics()
    for i in range(50):
        state, _ = driver.update(
            manifest,
            "left",
            field(i * 0.02),
            base,
            support,
            ContactPhase.SUSTAINED,
            i * 0.005,
        )
    assert len(driver.previous["left"]["motion_history"]) == 32
    duplicate, _ = driver.update(
        manifest, "left", base, base, support, ContactPhase.FREE, 0.245
    )
    assert duplicate == state
    assert len(driver.previous["left"]["motion_history"]) == 32
    with pytest.raises(ValueError, match="non-decreasing"):
        driver.update(
            manifest, "left", field(), base, support, ContactPhase.SUSTAINED, 0.2
        )
    driver.update(
        manifest,
        "left",
        field(),
        base,
        np.zeros_like(support),
        ContactPhase.SUSTAINED,
        0.3,
    )
    assert not driver.previous["left"]["motion_history"]
    fresh, _ = ContactDynamics().update(
        manifest, "left", field(), base, support, ContactPhase.SUSTAINED, 5
    )
    assert fresh["bend"] == [0, 0]


def test_subpixel_match_has_no_periodic_boundary():
    past = np.zeros((48, 48))
    past[20:25, -1] = 1
    current = np.roll(past, 1, axis=1)
    valid = np.ones_like(past, dtype=bool)
    moved, _ = _translation_scores(past, current, valid, valid, np.array([1 / 47, 0]))
    assert moved == 0


def test_long_source_gap_cannot_reuse_stale_motion():
    base, support, field = fixture()
    driver, manifest = ContactDynamics(), v3_manifest()
    driver.update(manifest, "left", field(), base, support, ContactPhase.SUSTAINED, 0)
    state, diag = driver.update(
        manifest, "left", field(1), base, support, ContactPhase.SUSTAINED, 1
    )
    assert not diag["motion_reliable"]
    assert state["bend"] == [0, 0]


def test_independent_reference_matches_moving_stop_reverse_missing_and_duplicates(
    monkeypatch,
):
    base, support, field = fixture()
    manifest, driver, previous = v3_manifest(), ContactDynamics(), {}
    monkeypatch.setattr(
        validation, "optical_field_support", lambda payload, _: (payload, None, support)
    )
    stream = [(i * 0.025, field(i * 0.04), ContactPhase.SUSTAINED) for i in range(35)]
    stream += [
        (0.875, field(1.36), ContactPhase.SUSTAINED),
        (0.875, field(8), ContactPhase.FREE),
    ]
    stream += [
        (0.9 + i * 0.025, field(1.36 - i * 0.04), ContactPhase.SUSTAINED)
        for i in range(20)
    ]
    stream += [(1.5, base, ContactPhase.FREE), (1.6, field(), ContactPhase.SUSTAINED)]
    for time, payload, phase in stream:
        actual, _ = driver.update(manifest, "left", payload, base, support, phase, time)
        expected, previous = validation._contact_reference(
            payload, base, phase, time, manifest, "left", previous
        )
        np.testing.assert_allclose(actual["bend"], expected["bend"], atol=1e-12)
        assert actual["permanent_core"] == expected["permanent_core"]


def test_f5_peak_uses_declared_strength_fraction():
    base, support, _ = fixture()
    manifest, driver = v3_manifest("F5"), ContactDynamics()
    driver.update(
        manifest, "left", base + 0.2, base, support, ContactPhase.SUSTAINED, 0
    )
    state, diag = driver.update(
        manifest, "left", base + 0.2, base, support, ContactPhase.SUSTAINED, 10
    )
    assert state["displacement_fraction"] == pytest.approx(
        manifest.parameters["displacement_fraction"]
        * (1 + 0.15 * diag["strength"])
        * state["contact_maturity"]
    )


@pytest.mark.parametrize("mode", ["gain", "offset", "mixed", "per_channel"])
@pytest.mark.parametrize("quantized", [False, True])
def test_wide_offcenter_whole_image_affine_photometry_is_not_motion(
    mode, quantized, monkeypatch
):
    base, support, _ = fixture()
    y, x = np.indices(base.shape[:2])
    bump = 0.2 * np.exp(-((x - 40) ** 2 + (y - 45) ** 2) / (2 * 15**2))
    fixed = base + bump[..., None]
    manifest, tracker, previous = v3_manifest(), ContactDynamics(), {}
    monkeypatch.setattr(
        validation, "optical_field_support", lambda payload, _: (payload, None, support)
    )
    for i in range(25):
        gain = 1 + i * 0.005 if mode in {"gain", "mixed"} else 1
        offset = i * 0.001 if mode in {"offset", "mixed"} else 0
        if mode == "per_channel":
            gain = 1 + i * np.array([0.005, 0.002, 0.003])
            offset = i * np.array([0.001, -0.0005, 0.0002])
        image = fixed * gain + offset
        if quantized:
            image = np.rint(image * 255) / 255
        state, diagnostic = tracker.update(
            manifest, "left", image, base, support, ContactPhase.SUSTAINED, i * 0.025
        )
        expected, previous = validation._contact_reference(
            image, base, ContactPhase.SUSTAINED, i * 0.025, manifest, "left", previous
        )
        assert not diagnostic["motion_reliable"]
        assert state["bend"] == [0, 0]
        assert expected["bend"] == [0, 0]
        if not quantized:
            assert diagnostic["photometric_stationary"] == (i > 0)


@pytest.mark.parametrize("quantized", [False, True])
@pytest.mark.parametrize("photometry", [False, True])
def test_real_subpixel_translation_with_global_photometry_remains_detectable(
    monkeypatch,
    quantized,
    photometry,
):
    base, support, field = fixture()
    manifest, tracker, previous = v3_manifest(), ContactDynamics(), {}
    reliable = 0
    monkeypatch.setattr(
        validation, "optical_field_support", lambda payload, _: (payload, None, support)
    )
    for i in range(41):
        image = field(i * 0.04)
        if photometry:
            image = image * (1 + i * 0.0001) + i * 0.00001
        if quantized:
            image = np.rint(image * 255) / 255
        state, diagnostic = tracker.update(
            manifest, "left", image, base, support, ContactPhase.SUSTAINED, i * 0.025
        )
        expected, previous = validation._contact_reference(
            image, base, ContactPhase.SUSTAINED, i * 0.025, manifest, "left", previous
        )
        reliable += diagnostic["motion_reliable"]
        assert not diagnostic["photometric_stationary"]
        np.testing.assert_allclose(state["bend"], expected["bend"], atol=1e-12)
    assert reliable > 15
    assert state["bend"][0] > 0.02


@pytest.mark.parametrize("code", OPS)
def test_v3_independent_validator_delivery_and_rejects_clean_substitution(code):
    clean, rest = optical_fixture()
    manifest = v3_manifest(code)
    result = apply_fault(clean, manifest, rest)
    assert result.validation.passed, result.validation
    matched, *_ = measure_optical(clean, clean, manifest, rest)
    assert not matched


@pytest.mark.parametrize("mode", ["gain", "offset", "mixed"])
def test_quantized_stop_with_continued_photometry_cannot_borrow_motion(
    mode, monkeypatch
):
    base, support, field = fixture()
    manifest, tracker, previous = v3_manifest(), ContactDynamics(), {}
    monkeypatch.setattr(
        validation, "optical_field_support", lambda payload, _: (payload, None, support)
    )
    stop_bend = None
    for i in range(65):
        image = field(min(i, 40) * 0.04)
        if mode in {"gain", "mixed"}:
            image = image * (1 + i * 0.0001)
        if mode in {"offset", "mixed"}:
            image = image + i * 0.00001
        image = np.rint(image * 255) / 255
        state, diagnostic = tracker.update(
            manifest, "left", image, base, support, ContactPhase.SUSTAINED, i * 0.025
        )
        expected, previous = validation._contact_reference(
            image, base, ContactPhase.SUSTAINED, i * 0.025, manifest, "left", previous
        )
        np.testing.assert_allclose(state["bend"], expected["bend"], atol=1e-12)
        if i == 40:
            stop_bend = np.asarray(state["bend"])
            assert np.linalg.norm(stop_bend) > 0.02
        if i > 40:
            assert not diagnostic["motion_reliable"]
            np.testing.assert_allclose(
                state["bend"], stop_bend * np.exp(-(i - 40) * 0.025 / 0.4), atol=1e-12
            )
