"""Explicit dose revision preserves the pronounced F3 and historical contracts."""

import json
from pathlib import Path

import numpy as np
import pytest
from test_enhanced_contract_v5 import inputs_and_contract

from robotactile.kernel.constants import F4_70_A2_60_REGISTRY_ID
from robotactile.kernel.manifests import FaultManifest
from robotactile.kernel.runtime import apply_fault
from robotactile.kernel.severity import severity_value
from robotactile.noise_contract import materialize_noise_contract

PROTOCOLS = Path(__file__).parents[1] / "examples/protocols"
BASE = PROTOCOLS / "mechanism_driven_v3_f3_pronounced.json"
REVISED = PROTOCOLS / "mechanism_driven_v3_f3_pronounced_f4_70_a2_60.json"


def test_explicit_revision_preserves_other12_and_timing():
    _, inputs, _, _ = inputs_and_contract(293)
    original = materialize_noise_contract(json.loads(BASE.read_text()), **inputs)
    revised = materialize_noise_contract(json.loads(REVISED.read_text()), **inputs)
    for label, manifest in original.items():
        if label not in {"F4-s5", "A2-s5"}:
            assert revised[label] == manifest
            if manifest is not None:
                assert revised[label].sha256 == manifest.sha256
    assert revised["F3-s5"].parameters["f3_intensity_variant"] == "pronounced_boundary_v1"
    for label in ("F4-s5", "A2-s5"):
        old, new = original[label], revised[label]
        assert new.start_index == old.start_index == 5
        assert new.stop_index == old.stop_index == 293
        assert new.operator_seed == old.operator_seed
        assert new.severity_registry == F4_70_A2_60_REGISTRY_ID
        assert new.sha256 != old.sha256
        assert FaultManifest.from_dict(new.to_dict()).sha256 == new.sha256
        assert new.reparameterized().sha256 == new.sha256
    f4 = revised["F4-s5"].to_dict()["parameters"]
    old_f4 = original["F4-s5"].to_dict()["parameters"]
    assert f4["occluded_area_fraction"] == 0.70
    assert old_f4["occluded_area_fraction"] == 0.90
    for key in ("diagnostic_profile", "occluded_area_fraction", "instance_descriptor_sha256"):
        f4.pop(key)
        old_f4.pop(key)
    assert f4 == old_f4
    a2 = revised["A2-s5"].parameters
    assert a2["dynamic_profile"] == "mechanism_driven_v3"
    assert a2["a2_end_policy"] == original["A2-s5"].parameters["a2_end_policy"]
    assert len(a2["erased_offsets"]) == 173
    spec = a2["event_dynamics"]
    assert spec["planned_erasure_count"] == 173
    assert spec["planned_recovery_count"] == 115
    assert spec["mechanism"] == "irregular_exact_count_bursts"
    assert min(spec["recovery_lengths"]) == 2
    assert max(spec["recovery_lengths"]) == 3
    assert 287 not in a2["erased_offsets"]
    assert len(original["A2-s5"].parameters["erased_offsets"]) == 282


@pytest.mark.parametrize("label", ["F4-s5", "A2-s5"])
def test_revised_delivery_and_canonical_dose_tampering(label):
    _, inputs, clean, rest = inputs_and_contract(32)
    contract = json.loads(REVISED.read_text())
    manifest = materialize_noise_contract(contract, **inputs)[label]
    result = apply_fault(clean, manifest, rest)
    assert result.validation.passed, result.validation
    if label == "F4-s5":
        p = manifest.parameters
        assert p["fullframe_mask_version"] == "ranked_center_square_v1"
        assert p["marker_policy"] == "occlude_including_markers_v1"
        assert tuple(p["fill_rgb"]) == (0, 0, 0)
        assert p["fill_mode"] == "constant_rgb_diagnostic"
        assert "rest_reference_sha256" not in p
        # All fixture pixels are nonzero: black pixels measure the actual mask.
        frame = result.records[5].observation.tactile[0].payload
        assert np.count_nonzero(np.all(frame == 0, axis=-1)) == round(0.7 * 48 * 48)
    document = manifest.to_dict()
    if label == "F4-s5":
        document["parameters"]["occluded_area_fraction"] = 0.9
    else:
        document["parameters"]["erased_offsets"].pop()
    with pytest.raises(ValueError):
        FaultManifest.from_dict(document)
    next(c for c in contract["live_conditions"] if c["label"] == label)["dose"] = 0.99
    with pytest.raises(ValueError, match="dose"):
        materialize_noise_contract(contract, **inputs)


def test_registry_is_narrow_and_old_doses_unchanged():
    for operator, dose in [("F4_local_nonresponsive_patch", 0.7), ("A2_frame_erasure", 0.6)]:
        assert severity_value(operator, 5, registry_id=F4_70_A2_60_REGISTRY_ID) == dose
        for level in (1, 2, 3, 4):
            with pytest.raises(ValueError):
                severity_value(operator, level, registry_id=F4_70_A2_60_REGISTRY_ID)
    with pytest.raises(KeyError):
        severity_value("F3_persistent_surface_artifact", 5, registry_id=F4_70_A2_60_REGISTRY_ID)
    assert severity_value("F4_local_nonresponsive_patch", 5, registry_id="sensor_fullframe_stress_v1") == 0.9
    assert severity_value("A2_frame_erasure", 5, registry_id="optical_decision_stress_v1") == 0.98
