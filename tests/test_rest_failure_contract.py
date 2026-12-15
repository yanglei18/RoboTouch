"""Only the explicitly selected F2/F7 change; no migration of old manifests."""

import json
from pathlib import Path

import numpy as np
import pytest
from test_challenge_contract_v7 import make

from robotactile.kernel.manifests import FaultManifest
from robotactile.kernel.runtime import apply_fault
from robotactile.noise_contract import materialize_noise_contract

TEMPLATE = (
    Path(__file__).parents[1]
    / "examples/protocols/mechanism_driven_v5_response_v1.json"
)


def test_only_f2_f7_change_and_roundtrip():
    _, previous, inputs, _, _ = make(601)
    updated = json.loads(TEMPLATE.read_text())
    old = materialize_noise_contract(previous, **inputs)
    new = materialize_noise_contract(updated, **inputs)
    assert old.keys() == new.keys()
    assert new["Clean"] is None
    for label, manifest in new.items():
        if manifest is None:
            continue
        assert manifest.sha256 == FaultManifest.from_dict(manifest.to_dict()).sha256
        assert manifest.sha256 == manifest.reparameterized().sha256
        assert manifest.start_index == 1 and manifest.stop_index == 601
        if label in {"F2-s5", "F7-s5"}:
            assert manifest.sha256 != old[label].sha256
            assert manifest.parameters["rest_reference_sha256"] == inputs["rest_reference_sha256"]
            assert manifest.severity_registry == "optical_rest_failure_v1"
        else:
            assert manifest.to_dict() == old[label].to_dict(), label


@pytest.mark.parametrize("label", ["F2-s5", "F7-s5"])
def test_new_optical_variants_validate_and_preserve_cold(label):
    _, _, inputs, clean, rest = make(61)
    contract = json.loads(TEMPLATE.read_text())
    manifest = materialize_noise_contract(contract, **inputs)[label]
    result = apply_fault(clean, manifest, rest)
    assert result.validation.passed, result.validation
    for slot in manifest.sensor_slots:
        np.testing.assert_array_equal(
            result.records[0].observation.sensor(slot).payload,
            clean[0].observation.sensor(slot).payload,
        )
