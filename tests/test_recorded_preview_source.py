"""Recorded-preview ingestion checks using explicitly fabricated tiny archives.

No fixture in this file is experimental evidence or an actual sensor recording.
"""

import hashlib
import json
import runpy
from pathlib import Path

import numpy as np
import pytest

from robotactile.kernel.contracts import ContactPhase, array_sha256, canonical_hash
from robotactile.kernel.rest_references import ReferenceSplit, RestReferenceBundle

SCRIPT = Path(__file__).parents[1] / "examples/preview/render_dynamic_noise.py"


def sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def write_json(path: Path, value: dict) -> None:
    path.write_text(json.dumps(value))


def bound_recording(tmp_path: Path, mutate=None):
    """Bind test arrays exactly as the historical source receipts bind real data."""
    n, h, w = 9, 8, 10
    rgb = np.arange(n * 2 * h * w * 3, dtype=np.uint8).reshape(n, 2, h, w, 3)
    arrays = {
        "tactile_rgb": rgb,
        "optical_reference_rgb": np.stack(
            (np.full((h, w, 3), 51, np.uint8), np.full((h, w, 3), 102, np.uint8))
        ),
        "source_time_s": np.arange(n, dtype=np.float64) / 60,
        "delivery_time_s": np.arange(n, dtype=np.float64) / 60,
        "source_step": np.arange(104, 104 + 2 * n, 2, dtype=np.int64),
        "depth_phase_code": np.array([[0, 2], [2, 0], [3, 2]] * 3, np.uint8),
        "depth_local_unloading_mask": np.zeros((n, 2, h, w), bool),
        "wrist_rgb": np.full((n, 6, 8, 3), 88, np.uint8),
        "proprio": np.arange(n * 8, dtype=np.float32).reshape(n, 8),
        "reference_indices": np.array([0, 1], np.int64),
    }
    if mutate:
        mutate(arrays)
    source = tmp_path / "lift_bottle_raw90.npz"
    np.savez_compressed(source, **arrays)
    receipt = tmp_path / "lift_bottle_receipt.json"
    write_json(
        receipt,
        {
            "binding": {"renderer_and_asset_sha256": {"TEST_ONLY_renderer": "a" * 64}},
            "episode": {"task": "lift_bottle", "raw_episode_id": 90},
            "spec": {
                "task": "lift_bottle",
                "raw_episode_id": 90,
                "raw_relative_path": "lift_bottle/clean/90.hdf5",
                "raw_hdf5_sha256": "b" * 64,
                "artifact": source.name,
                "artifact_sha256": sha(source),
                "rest_reference_kind": "official_calibration_zero_indentation_optical_field",
                "phase_semantics": "depth: 0 zero indentation; 2 indentation; 3 local unloading, not global release",
                "arrays": {
                    k: {
                        "shape": list(v.shape),
                        "dtype": str(v.dtype),
                        "sha256": array_sha256(v),
                    }
                    for k, v in arrays.items()
                },
            },
        },
    )
    calibration = {
        "version": "frozen_contact_scar_v1",
        "source_sha256": "c" * 64,
        "slots": {
            slot: {
                "center_xy": [0.5, 0.5],
                "slope": 0.0,
                "area_fractions": [0.3, 0.5, 0.7],
            }
            for slot in ("left", "right")
        },
    }
    protocol = tmp_path / "protocol.json"
    write_json(
        protocol,
        {
            "tasks": ["lift_bottle"],
            "semantics": {
                "manifests": {
                    "F3-s5": {"parameters": {"spatial_calibration": calibration}}
                }
            },
        },
    )
    rest = RestReferenceBundle(
        reference_id="preview-lift-bottle-taxim-zero-indentation-counterfactual",
        dataset_split=ReferenceSplit.SYNTHETIC_DEVELOPMENT,
        split_manifest_sha256=sha(receipt),
        source_artifact_sha256=sha(source),
        no_contact_predicate_id="source-receipt-zero-indentation-renderer-construction-not-observed-rest",
        no_contact_validation_sha256=sha(receipt),
        no_contact_verified=True,
        qualified_record_ids={
            s: f"counterfactual-zero-indentation-{s}" for s in ("left", "right")
        },
        calibration_sha256={
            s: canonical_hash({"TEST_ONLY_renderer": "a" * 64})
            for s in ("left", "right")
        },
        payloads={
            s: arrays["optical_reference_rgb"][j]
            for j, s in enumerate(("left", "right"))
        },
    )
    evidence = tmp_path / "historical-preview.json"
    write_json(
        evidence,
        {
            "source": {
                "path": str(source),
                "sha256": sha(source),
                "receipt": str(receipt),
                "receipt_sha256": sha(receipt),
            },
            "historical_spatial_calibration": {
                "path": str(protocol),
                "sha256": sha(protocol),
                "value": calibration,
            },
            "rest": {
                "kind": "official_calibration_zero_indentation_optical_field",
                "sha256": rest.sha256,
            },
        },
    )
    return (source, receipt, evidence), arrays


def load(paths, *, active_frames=6, source_hz=60):
    return runpy.run_path(str(SCRIPT))["load_recorded_source"](
        *paths, active_frames=active_frames, source_hz=source_hz
    )


def test_recorded_prefix_preserves_pixels_times_identities_and_each_slot(tmp_path):
    paths, arrays = bound_recording(tmp_path)
    result = load(paths)
    records, rest = result["records"], result["rest"]
    assert result["metadata"]["replay_record_seed"] == 90
    assert result["metadata"]["original_simulation_seed"] is None
    assert len(records) == 7  # No repetition/padding to a synthetic long horizon.
    np.testing.assert_array_equal(result["times"], arrays["source_time_s"][:7])
    assert rest.dataset_split is ReferenceSplit.SYNTHETIC_DEVELOPMENT
    for i, record in enumerate(records):
        assert record.observation.task == "lift_bottle"
        assert record.observation.seed == 90
        np.testing.assert_array_equal(record.observation.proprio, arrays["proprio"][i])
        np.testing.assert_array_equal(
            record.observation.vision["wrist"], arrays["wrist_rgb"][i]
        )
        for j, slot in enumerate(("left", "right")):
            np.testing.assert_array_equal(
                record.observation.sensor(slot).payload, arrays["tactile_rgb"][i, j]
            )
            np.testing.assert_array_equal(
                rest.payload_for(slot), arrays["optical_reference_rgb"][j]
            )
            provenance = record.provenance_for(slot)
            assert provenance.source_index == i
            assert provenance.source_time_s == arrays["source_time_s"][i]
            assert "SYNTHETIC:" not in provenance.physical_source_id
            expected = (
                ContactPhase.FREE
                if arrays["depth_phase_code"][i, j] == 0
                else ContactPhase.SUSTAINED
            )
            assert (
                provenance.phase is expected
            )  # code3 is local unloading, not RELEASE.


def test_short_recording_is_rejected_not_looped(tmp_path):
    paths, _ = bound_recording(tmp_path)
    with pytest.raises(ValueError):
        load(paths, active_frames=600)


def test_recorded_clock_cannot_be_relabelled(tmp_path):
    paths, _ = bound_recording(tmp_path)
    with pytest.raises(ValueError):
        load(paths, source_hz=120)


@pytest.mark.parametrize("field", ["source_time_s", "delivery_time_s", "source_step"])
def test_discontinuous_recording_is_rejected(tmp_path, field):
    def mutate(arrays):
        arrays[field][4] = arrays[field][3]

    paths, _ = bound_recording(tmp_path, mutate)
    with pytest.raises(ValueError):
        load(paths)


def test_rgb_dtype_is_not_silently_cast(tmp_path):
    paths, _ = bound_recording(
        tmp_path,
        lambda arrays: arrays.update(
            tactile_rgb=arrays["tactile_rgb"].astype(np.float32)
        ),
    )
    with pytest.raises((ValueError, TypeError)):
        load(paths)


def test_source_byte_tampering_is_rejected(tmp_path):
    paths, _ = bound_recording(tmp_path)
    paths[0].write_bytes(paths[0].read_bytes() + b"tampered")
    with pytest.raises(ValueError):
        load(paths)


def test_array_receipt_tampering_is_rejected(tmp_path):
    paths, _ = bound_recording(tmp_path)
    receipt = json.loads(paths[1].read_text())
    receipt["spec"]["arrays"]["tactile_rgb"]["sha256"] = "0" * 64
    write_json(paths[1], receipt)
    evidence = json.loads(paths[2].read_text())
    evidence["source"]["receipt_sha256"] = sha(paths[1])
    write_json(paths[2], evidence)
    with pytest.raises(ValueError):
        load(paths)


def test_unbound_spatial_template_is_rejected(tmp_path):
    paths, _ = bound_recording(tmp_path)
    evidence = json.loads(paths[2].read_text())
    evidence["historical_spatial_calibration"]["value"]["slots"]["left"][
        "center_xy"
    ] = [0.1, 0.2]
    write_json(paths[2], evidence)
    with pytest.raises(ValueError):
        load(paths)
