"""Offline preview binds dynamic rows without claiming model consumption."""

import json

import pytest
from test_dynamic_evidence import capture, episode

from robotactile.kernel.contracts import canonical_hash
from robotactile.observation_preview import extract_preview
from robotactile.preview_html import render_preview


def test_preview_emits_bound_slider_and_provenance(tmp_path):
    pytest.importorskip("ijson")
    pytest.importorskip("PIL")
    _, final = capture(length=11)
    source = tmp_path / "condition.json"
    source.write_text(json.dumps({"condition": "T2", "episode": episode(final)}))
    destination = tmp_path / "preview"
    result = extract_preview(source, destination, indices=(0, 5, 10))
    assert result["sampling"]["available_indices"] == [0, 5, 10]
    for frame in result["frames"]:
        assert frame["dynamics"]["row"]["step_index"] == frame["index"]
        assert not frame["model_input"]["captured_server_tensor"]
    assert (destination / "index.html").exists()
    assert "delivery index" in (destination / "index.html").read_text()


def test_preview_rejects_dynamic_hash_and_record_mismatch(tmp_path):
    pytest.importorskip("ijson")
    pytest.importorskip("PIL")
    _, final = capture()
    document = {"episode": episode(final)}
    row = document["episode"]["dynamic_evidence"]["rows"][0]
    row["clean_record_sha256"] = "a" * 64
    source = tmp_path / "condition.json"
    source.write_text(json.dumps(document))
    with pytest.raises(ValueError, match="hash/schema"):
        extract_preview(source, tmp_path / "rejected", indices=(0,))
    evidence = document["episode"]["dynamic_evidence"]
    evidence["evidence_sha256"] = canonical_hash(
        {k: v for k, v in evidence.items() if k != "evidence_sha256"}
    )
    source.write_text(json.dumps(document))
    with pytest.raises(ValueError, match="sampled record"):
        extract_preview(source, tmp_path / "rejected", indices=(0,))
    assert not (tmp_path / "rejected").exists()


def test_viewer_escapes_source_names():
    html = render_preview(
        {"condition": "</script><img onerror=alert(1)>", "frames": []}
    )
    assert "</script><img" not in html
    assert "\\u003c/script>" in html
