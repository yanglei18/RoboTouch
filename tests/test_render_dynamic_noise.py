"""Preview source fidelity and unchanged motion gates, without video encoding."""

import json
import runpy
from pathlib import Path

import numpy as np
from test_f3_pronounced import pronounced_manifest
from test_physical_optical_v3 import fixture

from robotactile.kernel.contracts import ContactPhase
from robotactile.kernel.optical.contact_dynamics import ContactDynamics

PREVIEW = runpy.run_path(
    str(Path(__file__).parents[1] / "examples/preview/render_dynamic_noise.py")
)


def test_trusted_analytic_fixture_matches_established_field():
    old_base, old_support, old_field = fixture()
    base, support, field = PREVIEW["trusted_motion_fixture"]()
    np.testing.assert_array_equal(base, old_base)
    np.testing.assert_array_equal(support, old_support)
    for shift in (0, 0.04, 1.6, 3.2):
        np.testing.assert_array_equal(field(shift), old_field(shift))


def test_true_60hz_sampling_preserves_reliable_motion_and_stop_gate():
    base, support, field = PREVIEW["trusted_motion_fixture"]()
    manifest, tracker = pronounced_manifest(), ContactDynamics()
    reliable = 0
    for i in range(121):
        _, diagnostic = tracker.update(
            manifest,
            "left",
            field(1.6 * i / 60),
            base,
            support,
            ContactPhase.SUSTAINED,
            i / 60,
        )
        reliable += diagnostic["motion_reliable"]
    assert reliable > 30
    for i in range(121, 151):
        _, diagnostic = tracker.update(
            manifest, "left", field(3.2), base, support, ContactPhase.SUSTAINED, i / 60
        )
        assert not diagnostic["motion_reliable"]


def test_synthetic_records_have_explicit_dense_source_clock():
    rgb, base, times, active = PREVIEW["synthetic_source"](61, 60)
    records, _ = PREVIEW["make_records"](rgb, base, times, active, 17)
    assert len(records) == 61
    for i, record in enumerate(records):
        assert record.observation.step_index == i
        for slot in ("left", "right"):
            provenance = record.provenance_for(slot)
            assert provenance.source_index == i
            assert provenance.source_time_s == i / 60
    np.testing.assert_allclose(np.diff(times), 1 / 60)


def test_actual_uint8_delivery_has_motion_reverse_and_stop_without_gate_changes():
    rgb, base, times, active = PREVIEW["synthetic_source"](121, 60)
    records, rest = PREVIEW["make_records"](rgb, base, times, active, 17)
    calibration = dict(
        version="frozen_contact_scar_v1",
        source_sha256="a" * 64,
        slots={
            s: dict(center_xy=[0.5, 0.5], slope=0.0, area_fractions=[0.3, 0.6, 0.85])
            for s in ("left", "right")
        },
    )
    contract = json.loads(
        (
            Path(__file__).parents[1] / "examples/protocols/mechanism_driven_v4.json"
        ).read_text()
    )
    manifest = PREVIEW["materialize_noise_contract"](
        contract,
        observation_horizon=121,
        sample_period_s=1 / 60,
        operator_seed=17,
        sensor_slots=("left", "right"),
        rest_reference_sha256=rest.sha256,
        spatial_calibration=calibration,
    )["F3-s5"]
    session = PREVIEW["StreamingFaultSession"](manifest, rest)
    diagnostics = []
    for record in records:
        session.deliver_one(record)
        diagnostics.append(
            session.last_diagnostics.get("slots", {}).get("left", {}).get("optical", {})
        )
    assert sum(d.get("motion_reliable", False) for d in diagnostics) > 40
    assert max(d.get("motion_history_frames", 0) for d in diagnostics) > 10
    assert diagnostics[25]["motion_xy"][0] > 0
    assert diagnostics[50]["motion_xy"][0] < 0
    assert all(not d.get("motion_reliable", False) for d in diagnostics[68:95])
    states = [
        d["state"]["boundary_displacement_fraction"]
        for d in diagnostics
        if "state" in d
    ]
    assert max(states) > 0.1 and min(states) < -0.1
