"""Offline sampling and evidence boundaries without a model dependency."""

import importlib.util
import json
import sys
from pathlib import Path

import numpy as np
import pytest

PREVIEW = Path(__file__).resolve().parents[1] / "examples" / "preview"
sys.path.insert(0, str(PREVIEW))
SPEC = importlib.util.spec_from_file_location(
    "sampled_noise_analysis", PREVIEW / "analyze_sampled_noise.py"
)
MODULE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MODULE)


def test_sampling_preserves_cold_and_only_full_commits():
    groups = MODULE.sampling_groups(281)
    assert groups[0] == [0]
    assert groups[1] == [3, 6, 9, 12]
    assert groups[2] == list(range(15, 37, 3))
    assert groups[-1] == list(range(255, 277, 3))
    assert len(groups) == 13
    assert sum(map(len, groups)) == 93
    assert MODULE.sampling_groups(280) == groups
    assert len(MODULE.sampling_groups(276)) == 12
    with pytest.raises(ValueError):
        MODULE.sampling_groups(12)


def test_collector_retains_input_not_placeholder():
    collector = MODULE.InputCollector()
    for count, latent_frames in ((1, 1), (4, 1), (8, 2)):
        array = np.full((2, 3, count, 5, 7), 0.75, np.float32)
        placeholder = collector.encode(array)
        assert placeholder.shape == (2, 1, latent_frames, 1, 1)
        assert not placeholder.any()
        array[:] = 0
        assert np.all(collector.inputs[-1] == 0.75)
    collector.clear_cache()
    assert collector.inputs == []


def test_long_source_is_bound_to_existing_preview_prefix():
    comparisons = {
        code: {"trajectory": [{"index": index} for index in range(281)]}
        for code in ("F3", "T1", "T3")
    }
    count = MODULE.preview_frame_count(comparisons, available=293)
    assert count == 281
    assert MODULE.sampling_groups(count)[-1][-1] == 276
    with pytest.raises(ValueError, match="complete comparison prefix"):
        MODULE.preview_frame_count(comparisons, available=280)
    comparisons["T3"]["trajectory"].pop()
    with pytest.raises(ValueError, match="lengths must agree"):
        MODULE.preview_frame_count(comparisons, available=293)


def test_metrics_cast_uint8_before_subtracting():
    result = MODULE.errors(np.array([0], np.uint8), np.array([255], np.uint8))
    assert result == {"mae": 255.0, "rmse": 255.0}
    with pytest.raises(ValueError):
        MODULE.errors(np.zeros(2), np.zeros(3))


@pytest.mark.parametrize("codes", [("F2", "F7"), ("A2",), ("C1", "T2")])
def test_any_registered_comparison_subset_preserves_dense_prefix(codes):
    comparisons = {code: {"trajectory": [{"index": i} for i in range(281)]} for code in codes}
    assert MODULE.preview_frame_count(comparisons, 293) == 281
    comparisons[codes[0]]["trajectory"][7]["index"] = 9
    with pytest.raises(ValueError, match="dense zero-based"):
        MODULE.preview_frame_count(comparisons, 293)


@pytest.mark.parametrize("codes", [(), ("F8",), ("Clean",)])
def test_empty_or_unknown_comparison_codes_rejected(codes):
    comparisons = {code: {"trajectory": [{"index": i} for i in range(281)]} for code in codes}
    with pytest.raises(ValueError, match="nonempty registered"):
        MODULE.preview_frame_count(comparisons, 293)


def test_reference_collects_cross_commit_local_residual():
    pytest.importorskip("cv2", reason="exact reference resizing requires optional cv2")
    from render_dynamic_noise import make_records

    rgb = np.broadcast_to(
        np.arange(37, dtype=np.uint8)[:, None, None, None, None] + 10, (37, 2, 4, 4, 3)
    ).copy()
    records, _ = make_records(rgb, rgb[0, 0], np.arange(37) / 60, np.ones(37, bool), 17)
    profile = MODULE.N0TactileProfile(
        image_size=(2, 2),
        slots=("left", "right"),
        sensor_ids=(0, 1),
        reverse_channels=False,
        local_mode="residual",
        global_zero=False,
        dtype="torch.float32",
        use_cfg=False,
        tactile_denoise=False,
        action_cold_clamp=False,
        action_per_frame=12,
        frame_chunk_size=2,
        video_timesteps=(1.0,),
        action_timesteps=(1.0,),
    )
    result = MODULE.collect_inputs(
        [row.observation for row in records], MODULE.sampling_groups(37), profile
    )
    assert [chunk.shape[2] for chunk in result["local"]] == [1, 4, 8]
    assert not result["global"][0].any()
    np.testing.assert_allclose(result["local"][2][:, :, 0], 3 / 255)
    np.testing.assert_allclose(result["global"][2][:, :, 0], 15 / 255)


def profile_document():
    return dict(
        image_size=[2, 2], slots=["left", "right"], sensor_ids=[0, 1],
        reverse_channels=False, local_mode="residual", global_zero=False,
        dtype="torch.float32", use_cfg=False, tactile_denoise=False,
        action_cold_clamp=False, action_per_frame=12, frame_chunk_size=2,
        video_timesteps=[1.0], action_timesteps=[1.0],
    )


def test_historical_json_missing_revision_is_explicitly_legacy(tmp_path):
    path = tmp_path / "historical-profile.json"
    path.write_text(json.dumps(profile_document()))
    original = path.read_bytes()
    profile, evidence = MODULE.load_profile(path)
    assert profile.normalization_revision == "legacy_chunk_max_v0"
    assert evidence["status"] == "legacy_missing_revision"
    assert evidence["normalization_revision_source"] == "legacy_missing_revision"
    assert evidence["profile"]["normalization_revision"] == "legacy_chunk_max_v0"
    assert not evidence["serving_match_independently_verified"]
    assert path.read_bytes() == original
    # New programmatic construction still deliberately defaults to corrected math.
    assert MODULE.N0TactileProfile(**profile_document()).normalization_revision == "uint8_fixed_255_v1"


@pytest.mark.parametrize("revision", ["legacy_chunk_max_v0", "uint8_fixed_255_v1"])
def test_explicit_profile_revision_and_evidence_are_preserved(tmp_path, revision):
    path = tmp_path / "explicit-profile.json"
    value = profile_document()
    value["normalization_revision"] = revision
    path.write_text(json.dumps(value))
    profile, evidence = MODULE.load_profile(path)
    assert profile.normalization_revision == revision
    assert evidence["status"] == "caller_supplied_explicit_profile"
    assert evidence["normalization_revision_source"] == "explicit_profile_field"
    assert evidence["profile_sha256"] == MODULE.canonical_hash(evidence["profile"])
    assert evidence["file_sha256"] == MODULE.file_sha256(path)


@pytest.mark.parametrize("revision", [None, "auto", "", 255])
def test_invalid_explicit_profile_revision_is_not_treated_as_missing(tmp_path, revision):
    path = tmp_path / "invalid-profile.json"
    value = profile_document()
    value["normalization_revision"] = revision
    path.write_text(json.dumps(value))
    with pytest.raises(ValueError, match="unsupported or incomplete"):
        MODULE.load_profile(path)


def test_nonobject_profile_is_rejected(tmp_path):
    path = tmp_path / "invalid-profile.json"
    path.write_text("[]")
    with pytest.raises(ValueError, match="must be an object"):
        MODULE.load_profile(path)


@pytest.mark.parametrize("label", ["Clean", "T1-s5", "T2-s5", "T3-s5", "A2-s5"])
def test_sampled_archive_preserves_per_slot_source_and_delivery_times(tmp_path, label):
    from test_challenge_contract_v7 import make

    from robotactile.kernel.streaming.session import StreamingFaultSession
    from robotactile.noise_contract import materialize_noise_contract

    _, contract, inputs, clean, rest = make(301)
    manifest = materialize_noise_contract(contract, **inputs)[label]
    session = StreamingFaultSession(manifest, rest) if manifest else None
    delivered = [session.deliver_one(record) if session else record for record in clean]
    indices = np.array([i for group in MODULE.sampling_groups(301) for i in group])
    output = tmp_path / "sampled.npz"
    np.savez_compressed(output, **MODULE.sampled_provenance(delivered, indices))
    with np.load(output, allow_pickle=False) as archive:
        assert archive["sampled_schema"].item() == "robotactile.sampled-tactile.v2"
        assert archive["slot_ids"].tolist() == ["left", "right"]
        np.testing.assert_array_equal(archive["delivery_indices"], indices)
        for key in ("source_indices", "source_time_s", "delivery_time_s"):
            assert archive[key].shape == (len(indices), 2)
        np.testing.assert_allclose(
            archive["delivery_time_s"], np.broadcast_to(indices[:, None] / 60, (len(indices), 2))
        )
        for row, index in enumerate(indices):
            for side, slot in enumerate(("left", "right")):
                provenance = delivered[index].provenance_for(slot)
                if provenance.source_index is None:
                    assert archive["source_indices"][row, side] == -1
                    assert np.isnan(archive["source_time_s"][row, side])
                else:
                    assert archive["source_indices"][row, side] == provenance.source_index
                    assert archive["source_time_s"][row, side] == provenance.source_time_s
                    assert archive["source_time_s"][row, side] == pytest.approx(provenance.source_index / 60)
        if label == "T3-s5":
            np.testing.assert_allclose(archive["source_time_s"][:, 0], indices / 60)
            assert np.any(archive["source_time_s"][:, 1] < indices / 60)
        elif label.startswith(("T1", "T2")):
            assert np.any(archive["source_time_s"] < archive["delivery_time_s"])
        elif label == "A2-s5":
            assert np.isnan(archive["source_time_s"]).any()
        else:
            np.testing.assert_array_equal(archive["source_time_s"], archive["delivery_time_s"])
