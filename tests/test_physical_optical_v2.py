"""Synthetic optical surrogate checks, not calibrated contact physics."""

import numpy as np
import pytest
from test_contact_dynamics import OPS, manifest_for
from test_dynamic_noise import optical_fixture

from robotactile.kernel.contracts import ContactPhase
from robotactile.kernel.manifests import FaultManifest, Observability
from robotactile.kernel.optical.contact_dynamics import ContactDynamics
from robotactile.kernel.optical.delivery import OpticalDelivery
from robotactile.kernel.optical.dynamics import (
    DYNAMIC_PROFILE,
    LEGACY_DYNAMIC_PROFILE,
    dynamic_contact_warp,
    dynamic_patch_weight,
    dynamic_surface_mask,
    realization,
)
from robotactile.kernel.optical.fields import OpticalHistorySupportError, spatial_weight
from robotactile.kernel.optical.stress_templates import ranked_spatial_mask
from robotactile.kernel.runtime import apply_fault


def v2_manifest(code, rest):
    old = manifest_for(code, rest)
    doc = old.to_dict()
    doc["parameters"]["dynamic_profile"] = DYNAMIC_PROFILE
    del doc["parameters"]["dynamics"]
    del doc["parameters"]["instance_descriptor_sha256"]
    return FaultManifest.from_dict(doc)


@pytest.mark.parametrize("code", OPS)
def test_v2_delivery_independent_reference_and_reset(code):
    clean, rest = optical_fixture()
    manifest = v2_manifest(code, rest)
    result = apply_fault(clean, manifest, rest)
    assert result.validation.passed, result.validation
    a, b = OpticalDelivery(manifest, rest), OpticalDelivery(manifest, rest)
    for frame in clean:
        x, y = a.deliver(frame), b.deliver(frame)
        for slot in manifest.sensor_slots:
            assert np.array_equal(
                x.observation.sensor(slot).payload, y.observation.sensor(slot).payload
            )


def test_f1_bounded_event_dwell_offset_and_actual_variation():
    _, rest = optical_fixture()
    m = v2_manifest("F1", rest)
    values = [realization(m, "left", t) for t in np.linspace(0, 10, 201)]
    gains = np.array([x["target_gain_rgb"] for x in values])
    baseline = np.asarray(m.parameters["target_gain_rgb"])
    assert np.all(gains <= baseline + 1e-12)
    assert np.all(gains >= baseline * 0.42 - 1e-12)
    assert np.max(np.ptp(gains, axis=0)) > 0.05
    assert values[0] == values[1]
    assert all(
        tuple(x["target_offset_rgb"]) == tuple(m.parameters["target_offset_rgb"])
        for x in values
    )


def test_f2_never_reduces_original_weight_and_unloads():
    _, rest = optical_fixture()
    m = v2_manifest("F2", rest)
    driver = ContactDynamics()
    base = np.full((96, 96, 3), 0.4)
    support = np.ones((96, 96), bool)
    original = spatial_weight(base.shape, m.parameters)
    for i in range(21):
        state, _ = driver.update(
            m, "left", base + 0.2, base, support, ContactPhase.SUSTAINED, i / 10
        )
        weight = dynamic_patch_weight(base.shape, m.parameters, state)
        assert np.all(weight >= original)
        np.testing.assert_array_equal(weight[original > 0], original[original > 0])
    assert np.any(weight > original)
    final, _ = driver.update(m, "left", base, base, support, ContactPhase.FREE, 12)
    assert final["strength"] < 0.0001
    assert np.all(dynamic_patch_weight(base.shape, m.parameters, final) >= original)


def test_f3_permanent_core_survives_bending_and_no_spontaneous_motion():
    _, rest = optical_fixture()
    m = v2_manifest("F3", rest)
    driver = ContactDynamics()
    base = np.full((96, 96, 3), 0.4)
    support = np.ones((96, 96), bool)
    for i in range(10):
        state, diag = driver.update(
            m, "left", base + 0.2, base, support, ContactPhase.SUSTAINED, i / 10
        )
        assert not diag["motion_reliable"]
        assert state["bend"] == [0, 0]
    core = ranked_spatial_mask(
        base.shape,
        tuple(state["center_xy"]),
        state["area_fraction"],
        slope=state["baseline_slope"],
    )
    state["bend"] = [0.075, 0]
    bent = dynamic_surface_mask(base.shape, state, state["area_fraction"])
    assert np.all(bent[core])
    assert bent.sum() > core.sum()
    state["bend"] = [0, 0]
    assert np.array_equal(
        dynamic_surface_mask(base.shape, state, state["area_fraction"]), core
    )


def test_legacy_roundtrip_preserves_profile_and_parameters():
    clean, rest = optical_fixture()
    golden = {
        "F1": (
            "e59acb3e89c495ad5f09f9d8b6d66cb1b24493d67f8c613c8f41aef9d7bedb63",
            "bc3c0f94fe7fab910ff2ad804760a41645a68c526e1a6bf875fc7a75454746ba",
        ),
        "F2": (
            "07ee40a12b5574137f2cf3966f6783ef45fe6d3d1c19957c8a4700e28d855b3d",
            "d08dfd64ecc0dd067b59fc56a22f3249f7a437cd85060d2837478345d5957bb5",
        ),
        "F3": (
            "a8f253dc98cf366493f05537d7ded8dcd7be6f69bf4b518d06b8808cf8525f02",
            "b46fca9453cf31cb35dd16c195133f5c9758cfd90887bf14c77d2b91292ba165",
        ),
        "F5": (
            "2ec852710b895f991f28b2d804b42e164793019582a8b0061f6a221316e678e8",
            "175bd7d9348357b1a376f341bfdc71ceb309efed5611d86b1b0d661743932cf1",
        ),
        "F6": (
            "c940a7260e21662a4082dbedaf2ed7198169d374c568219fc44abf58cfa48fd6",
            "66037a9305c9ffd10fe188ee5a8b18a71cab53cc349e20ca9e4c3020c15af1a8",
        ),
    }
    for code in OPS:
        old = manifest_for(code, rest)
        replay = FaultManifest.from_dict(old.to_dict())
        assert replay.to_dict() == old.to_dict()
        assert replay.parameters["dynamic_profile"] == LEGACY_DYNAMIC_PROFILE
        assert old.sha256 == golden[code][0]
        assert apply_fault(clean, old, rest).trace_sha256 == golden[code][1]


def test_f5_causal_gate_duplicate_time_release_reset_and_fold_rejection():
    _, rest = optical_fixture()
    m = v2_manifest("F5", rest)
    driver = ContactDynamics()
    base = np.full((48, 48, 3), 0.4)
    support = np.ones((48, 48), bool)
    initial, _ = driver.update(
        m, "left", base + 0.2, base, support, ContactPhase.SUSTAINED, 0
    )
    assert initial["displacement_fraction"] == 0
    loaded, _ = driver.update(
        m, "left", base + 0.2, base, support, ContactPhase.SUSTAINED, 2
    )
    assert (
        m.parameters["displacement_fraction"]
        <= loaded["displacement_fraction"]
        <= 1.1 * m.parameters["displacement_fraction"]
    )
    duplicate, _ = driver.update(m, "left", base, base, support, ContactPhase.FREE, 2)
    assert duplicate == loaded
    free, _ = driver.update(m, "left", base, base, support, ContactPhase.FREE, 4)
    assert free["displacement_fraction"] < loaded["displacement_fraction"] * 0.001
    fresh, _ = ContactDynamics().update(
        m, "left", base + 0.2, base, support, ContactPhase.SUSTAINED, 2
    )
    assert fresh == initial
    with pytest.raises(ValueError, match="fold"):
        dynamic_contact_warp(
            np.zeros_like(base, dtype=np.uint8), dict(loaded, displacement_fraction=0.4)
        )
    payload = np.indices((48, 48))[0][..., None].repeat(3, axis=2).astype(np.uint8)
    warped = dynamic_contact_warp(payload, loaded)
    assert np.array_equal(warped[[0, -1]], payload[[0, -1]])


def test_f6_fast_and_slow_decay_exact_duplicate_and_reset():
    _, rest = optical_fixture()
    m = FaultManifest(
        OPS["F6"],
        5,
        17,
        0,
        500,
        ("left", "right"),
        Observability.BLIND,
        dict(
            sample_period_s=0.05,
            rest_reference_sha256=rest.sha256,
            dynamic_profile=DYNAMIC_PROFILE,
        ),
        severity_registry="optical_decision_stress_v1",
    )
    d = OpticalDelivery(m, rest)
    base = rest.payload_for("left")
    loaded = (base.astype(int) + 30).astype(np.uint8)
    d._transform(loaded, "left", 0, 0)
    d._transform(loaded, "left", 1, 2)
    fast = d._memory["left"][1].copy()
    slow = d._slow_memory["left"].copy()
    d._transform(base, "left", 2, 12, ContactPhase.FREE)
    assert m.parameters["history_mix"] == 0.97
    assert m.parameters["recovery_tau_s"] == 10
    np.testing.assert_allclose(d._memory["left"][1], fast * np.exp(-1))
    np.testing.assert_allclose(d._slow_memory["left"], slow * np.exp(-0.5))
    frozen = d._slow_memory["left"].copy()
    d._transform(loaded, "left", 3, 12)
    np.testing.assert_array_equal(d._slow_memory["left"], frozen)
    assert not OpticalDelivery(m, rest)._slow_memory


def test_f3_trusted_translation_drives_reversible_bend():
    _, rest = optical_fixture()
    m = v2_manifest("F3", rest)
    d = ContactDynamics()
    yy, xx = np.mgrid[:48, :48]
    baseline = np.full((48, 48, 3), 0.4)
    for i in range(5):
        bump = 0.15 * np.exp(-((xx - (21 + i)) ** 2 + (yy - 24) ** 2) / 12)
        state, diagnostic = d.update(
            m,
            "left",
            baseline + bump[..., None],
            baseline,
            np.ones((48, 48), bool),
            ContactPhase.SUSTAINED,
            i * 0.1,
        )
    assert diagnostic["motion_reliable"]
    assert 0 < np.linalg.norm(state["bend"]) <= 0.075
    released, _ = d.update(
        m, "left", baseline, baseline, np.ones((48, 48), bool), ContactPhase.FREE, 4
    )
    assert np.linalg.norm(released["bend"]) < 0.001
    assert released["center_xy"] == state["center_xy"]


def test_f6_unsupported_history_cannot_become_visible():
    _, rest = optical_fixture()
    m = v2_manifest("F6", rest)
    delivery = OpticalDelivery(m, rest)
    base = rest.payload_for("left")
    delivery._transform(np.zeros_like(base), "left", 5, 0)
    with pytest.raises(OpticalHistorySupportError):
        delivery._transform(base, "left", 6, 0.05)


def synthetic_f3_sequence():
    """Uncalibrated synthetic driver, deliberately not recorded sensor data."""
    _, rest = optical_fixture()
    manifest = v2_manifest("F3", rest)
    driver = ContactDynamics()
    yy, xx = np.mgrid[:48, :48]
    baseline = np.full((48, 48, 3), 0.4)
    positions = list(range(21, 28)) + list(range(26, 18, -1)) + [19] * 20
    frames = []
    for index, x in enumerate(positions):
        bump = 0.15 * np.exp(-((xx - x) ** 2 + (yy - 24) ** 2) / 12)
        field = baseline + bump[..., None]
        state, diagnostic = driver.update(
            manifest,
            "left",
            field,
            baseline,
            np.ones((48, 48), bool),
            ContactPhase.SUSTAINED,
            index * 0.1,
        )
        mask = dynamic_surface_mask(field.shape, state, state["area_fraction"])
        frames.append((field, state, diagnostic, mask))
    return manifest, positions, frames


def test_f3_v2_actual_trusted_motion_preserves_core_reverses_and_settles():
    _, _, frames = synthetic_f3_sequence()
    first = frames[0][1]
    core = ranked_spatial_mask(
        frames[0][0].shape,
        tuple(first["center_xy"]),
        first["area_fraction"],
        slope=first["baseline_slope"],
    )
    for _, state, _, mask in frames:
        assert state["center_xy"] == first["center_xy"]
        assert np.all(mask[core])
    assert frames[6][2]["motion_reliable"] and frames[14][2]["motion_reliable"]
    assert frames[6][1]["bend"][0] > 0.03
    assert frames[14][1]["bend"][0] < -0.03
    assert frames[6][3].sum() > core.sum()
    assert frames[14][3].sum() > core.sum()
    assert not frames[-1][2]["motion_reliable"]
    assert np.linalg.norm(frames[-1][1]["bend"]) < 0.001
    for before, after in zip(frames[15:-1], frames[16:], strict=True):
        assert np.linalg.norm(after[1]["bend"]) < np.linalg.norm(before[1]["bend"])


def test_f5_stress_maximum_radius_preserved_and_full_peak_is_fold_free():
    _, rest = optical_fixture()
    m = FaultManifest(
        OPS["F5"],
        5,
        17,
        0,
        500,
        ("left", "right"),
        Observability.BLIND,
        dict(
            sample_period_s=0.05,
            rest_reference_sha256=rest.sha256,
            dynamic_profile=DYNAMIC_PROFILE,
        ),
        severity_registry="optical_decision_stress_v1",
    )
    assert m.parameters["support_radius_fraction"] == 0.48
    assert m.parameters["displacement_fraction"] == 0.20
    assert 8 * 0.22 / (3 * np.sqrt(3) * 0.48) < 1
    d = ContactDynamics()
    base = np.full((48, 48, 3), 0.4)
    support = np.ones((48, 48), bool)
    d.update(m, "left", base + 0.2, base, support, ContactPhase.SUSTAINED, 0)
    state, _ = d.update(
        m, "left", base + 0.2, base, support, ContactPhase.SUSTAINED, 10
    )
    assert state["displacement_fraction"] == 0.22 or np.isclose(
        state["displacement_fraction"], 0.22
    )
    payload = (np.arange(48 * 48 * 3).reshape(48, 48, 3) % 256).astype(np.uint8)
    warped = dynamic_contact_warp(payload, state)
    assert not np.array_equal(warped, payload)
    with pytest.raises(ValueError, match="interior"):
        dynamic_contact_warp(payload, dict(state, center_xy=[0.2, 0.5]))


def test_f5_weak_credible_contact_matures_without_permanent_dilution():
    _, rest = optical_fixture()
    manifest = v2_manifest("F5", rest)
    state = ContactDynamics()
    baseline = np.full((48, 48, 3), 0.4)
    support = np.ones((48, 48), bool)
    # This signal is credible but well below proxy saturation (0.15).
    weak = baseline + 0.03
    state.update(manifest, "left", weak, baseline, support, ContactPhase.SUSTAINED, 0)
    mature, diagnostic = state.update(
        manifest, "left", weak, baseline, support, ContactPhase.SUSTAINED, 20
    )
    assert diagnostic["driver_available"]
    assert diagnostic["proxy"] < 0.4
    assert (
        manifest.parameters["displacement_fraction"]
        <= mature["displacement_fraction"]
        <= 1.1 * manifest.parameters["displacement_fraction"]
    )
    unavailable, _ = state.update(
        manifest,
        "left",
        weak,
        baseline,
        np.zeros_like(support),
        ContactPhase.SUSTAINED,
        22,
    )
    assert (
        unavailable["displacement_fraction"] < mature["displacement_fraction"] * 0.001
    )
    assert unavailable["angle"] == mature["angle"]
