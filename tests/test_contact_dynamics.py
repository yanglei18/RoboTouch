"""Formal optical mechanisms on clean image fixtures; no hardware calibration claims."""

from dataclasses import replace

import numpy as np
import pytest
from test_dynamic_noise import optical_fixture

from robotactile.kernel.contracts import ContactPhase
from robotactile.kernel.manifests import FaultManifest, Observability
from robotactile.kernel.optical.contact_dynamics import ContactDynamics
from robotactile.kernel.optical.delivery import OpticalDelivery
from robotactile.kernel.optical.dynamics import (
    LEGACY_DYNAMIC_PROFILE as DYNAMIC_PROFILE,
)
from robotactile.kernel.optical.dynamics import dynamic_contact_warp
from robotactile.kernel.optical.validation import _contact_reference, measure_optical
from robotactile.kernel.runtime import apply_fault

OPS = {
    "F1": "F1_global_response_drift",
    "F2": "F2_spatial_sensitivity_loss",
    "F3": "F3_persistent_surface_artifact",
    "F5": "F5_contact_shape_distortion",
    "F6": "F6_history_residual_imprint",
}


def manifest_for(code, rest):
    parameters = dict(sample_period_s=0.05, dynamic_profile=DYNAMIC_PROFILE)
    parameters["rest_reference_sha256"] = rest.sha256
    if code == "F3":
        parameters["spatial_calibration"] = dict(
            version="frozen_contact_scar_v1",
            source_sha256="a" * 64,
            slots={
                slot: dict(
                    center_xy=[0.5, 0.5], slope=0.0, area_fractions=[0.3, 0.6, 0.85]
                )
                for slot in ("left", "right")
            },
        )
    return FaultManifest(
        OPS[code],
        5,
        17,
        5,
        44,
        ("left", "right"),
        Observability.BLIND,
        parameters,
        severity_registry="optical_contact_stress_v2"
        if code == "F3"
        else "optical_marker_v1",
    )


@pytest.mark.parametrize("code", OPS)
def test_delivery_independent_reference_and_reset(code):
    clean, rest = optical_fixture()
    manifest = manifest_for(code, rest)
    result = apply_fault(clean, manifest, rest)
    assert result.validation.passed, result.validation
    first, second = OpticalDelivery(manifest, rest), OpticalDelivery(manifest, rest)
    for frame in clean:
        a, b = first.deliver(frame), second.deliver(frame)
        for slot in manifest.sensor_slots:
            assert np.array_equal(
                a.observation.sensor(slot).payload, b.observation.sensor(slot).payload
            )
        assert first.last_diagnostics == second.last_diagnostics
    assert manifest.parameters["dynamic_profile"] == DYNAMIC_PROFILE


def test_f3_free_hold_stable_convergence_and_duplicate_time():
    _, rest = optical_fixture()
    manifest = manifest_for("F3", rest)
    baseline = np.full((48, 48, 3), 0.4)
    field = baseline.copy()
    field[15:33, 15:33] += 0.12
    support = np.ones((48, 48), bool)
    dynamics = ContactDynamics()
    states = []
    for i in range(100):
        state, diag = dynamics.update(
            manifest, "left", field, baseline, support, ContactPhase.SUSTAINED, i * 0.1
        )
        states.append(state)
        assert not diag["motion_reliable"]
    assert abs(states[-1]["slope"] - states[-2]["slope"]) < 1e-10
    held, _ = dynamics.update(
        manifest, "left", baseline, baseline, support, ContactPhase.FREE, 10.0
    )
    assert held == states[-1]
    duplicate, _ = dynamics.update(
        manifest, "left", field * 2, baseline, support, ContactPhase.SUSTAINED, 10.0
    )
    assert duplicate == held
    with pytest.raises(ValueError, match="non-decreasing"):
        dynamics.update(
            manifest, "left", field, baseline, support, ContactPhase.SUSTAINED, 9.0
        )


def test_missing_driver_never_moves_f3():
    _, rest = optical_fixture()
    m = manifest_for("F3", rest)
    driver = ContactDynamics()
    f = np.ones((48, 48, 3)) * 0.6
    b = np.ones_like(f) * 0.4
    initial, _ = driver.update(
        m, "left", f, b, np.ones((48, 48), bool), ContactPhase.SUSTAINED, 0.0
    )
    missing, diag = driver.update(
        m, "left", f, b, np.zeros((48, 48), bool), ContactPhase.SUSTAINED, 5.0
    )
    assert initial == missing
    assert not diag["driver_available"]


def test_f5_fixed_anchor_and_support_bounds():
    _, rest = optical_fixture()
    m = manifest_for("F5", rest)
    assert tuple(m.parameters["dynamics"]["anchor_xy"]) == (0.5, 0.5)
    driver = ContactDynamics()
    base = np.full((48, 48, 3), 0.4)
    state, _ = driver.update(
        m,
        "left",
        base + 0.1,
        base,
        np.ones((48, 48), bool),
        ContactPhase.SUSTAINED,
        0.0,
    )
    with pytest.raises(ValueError, match="minimum side"):
        dynamic_contact_warp(np.zeros((32, 32, 3), np.uint8), state)
    warped = dynamic_contact_warp(
        np.arange(48 * 48 * 3, dtype=np.uint8).reshape(48, 48, 3), state
    )
    assert warped.dtype == np.uint8


def test_f6_diagnostics_detached_and_coefficients_fixed():
    clean, rest = optical_fixture()
    m = manifest_for("F6", rest)
    delivery = OpticalDelivery(m, rest)
    for frame in clean[:20]:
        delivery.deliver(frame)
        snapshot = delivery.last_diagnostics
        for slot in snapshot:
            assert snapshot[slot]["state"]["history_mix"] == m.parameters["history_mix"]
            snapshot[slot]["state"]["history_mix"] = -1
            assert delivery.last_diagnostics[slot]["state"]["history_mix"] >= 0


def test_independent_reference_detects_tampered_delivery():
    clean, rest = optical_fixture()
    m = manifest_for("F3", rest)
    delivery = OpticalDelivery(m, rest)
    frames = [delivery.deliver(frame) for frame in clean]
    frame = frames[12]
    sensors = list(frame.observation.tactile)
    sensors[0] = replace(sensors[0], payload=np.zeros_like(sensors[0].payload))
    frames[12] = replace(
        frame, observation=replace(frame.observation, tactile=tuple(sensors))
    )
    assert not measure_optical(clean, frames, m, rest)[0]


def test_f1_slow_drift_is_bounded_after_ramp():
    clean, rest = optical_fixture(length=1000, constant=True)
    p = dict(
        sample_period_s=0.05,
        rest_reference_sha256=rest.sha256,
        dynamic_profile=DYNAMIC_PROFILE,
    )
    m = FaultManifest(
        OPS["F1"],
        5,
        17,
        5,
        1000,
        ("left", "right"),
        Observability.BLIND,
        p,
        severity_registry="optical_contact_stress_v2",
    )
    d = OpticalDelivery(m, rest)
    gains = []
    for frame in clean:
        d.deliver(frame)
        if frame.observation.step_index >= 10:
            gains.append(d.last_diagnostics["left"]["state"]["gain_rgb"])
    target = np.asarray(m.parameters["target_gain_rgb"])
    values = np.asarray(gains)
    assert np.all(np.abs(values - target) <= target * 0.05 + 1e-12)
    assert np.max(np.ptp(values, axis=0)) > 0
    assert np.max(np.abs(np.diff(values, axis=0))) < 0.001


def test_moving_contact_changes_local_bend_not_anchor():
    _, rest = optical_fixture()
    m = manifest_for("F3", rest)
    d = ContactDynamics()
    yy, xx = np.mgrid[:48, :48]
    baseline = np.full((48, 48, 3), 0.4)
    states = []
    for i in range(5):
        bump = 0.15 * np.exp(-((xx - (21 + i)) ** 2 + (yy - 24) ** 2) / 12)
        state, diag = d.update(
            m,
            "left",
            baseline + bump[..., None],
            baseline,
            np.ones((48, 48), bool),
            ContactPhase.SUSTAINED,
            i * 0.1,
        )
        states.append(state)
    assert diag["motion_reliable"]
    assert states[0]["bend"] != states[-1]["bend"]
    assert all(state["center_xy"] == [0.5, 0.5] for state in states)


@pytest.mark.parametrize(
    "positions",
    [list(range(28, 19, -1)), [20, 21, 22, 23, 24, 25, 24, 23, 22, 21, 20, 19, 18, 17]],
)
def test_f5_heading_tracks_left_motion_and_true_180_reversal(positions):
    _, rest = optical_fixture()
    manifest = manifest_for("F5", rest)
    dynamics = ContactDynamics()
    yy, xx = np.mgrid[:48, :48]
    baseline = np.full((48, 48, 3), 0.4)
    support = np.ones((48, 48), bool)
    reference_history = {}
    angles = []
    reliable = []
    for i, position in enumerate(positions):
        bump = 0.15 * np.exp(-((xx - position) ** 2 + (yy - 24) ** 2) / 12)
        payload = np.rint(255 * (baseline + bump[..., None])).astype(np.uint8)
        field = payload.astype(float) / 255
        state, diag = dynamics.update(
            manifest, "left", field, baseline, support, ContactPhase.SUSTAINED, 0.1 * i
        )
        expected, reference_history = _contact_reference(
            payload,
            baseline,
            ContactPhase.SUSTAINED,
            0.1 * i,
            manifest,
            "left",
            reference_history,
        )
        assert abs(np.cos(state["angle"]) - np.cos(expected["angle"])) < 1e-12
        assert abs(np.sin(state["angle"]) - np.sin(expected["angle"])) < 1e-12
        angles.append(state["angle"])
        reliable.append(diag["motion_reliable"])
    assert all(reliable[1:])
    # Independent direction properties expose a shared production/reference bug.
    assert np.cos(angles[-1]) < -0.9
    if positions[1] < positions[0]:
        assert all(np.cos(angle) < -0.99 for angle in angles[1:])
    else:
        assert np.cos(angles[5]) > 0.99
        assert 0 < angles[6] < np.pi  # Explicit counterclockwise antipodal tie.
        assert np.max(np.abs(np.diff(angles[5:]))) < np.pi * 0.25


@pytest.mark.parametrize("code", ["F2", "F3", "F5"])
def test_contact_initialization_has_no_pre_onset_warmup(code):
    clean, rest = optical_fixture(constant=True)
    manifest = manifest_for(code, rest)
    delivery = OpticalDelivery(manifest, rest)
    for frame in clean[: manifest.start_index]:
        delivery.deliver(frame)
        assert delivery.last_diagnostics == {}
        assert delivery._contact_dynamics.previous == {}
    delivery.deliver(clean[manifest.start_index])
    for state in delivery.last_diagnostics.values():
        assert state["strength"] == 0
        assert state["dt_s"] == 0
