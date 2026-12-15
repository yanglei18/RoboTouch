"""Real manifest/delivery diagnostic binding, not physical authentication."""

import json
from copy import deepcopy
from dataclasses import replace

import pytest

from robotactile.engine import EpisodeResult
from robotactile.kernel.closed_loop.delivery import (
    IdentityDeliverySession,
    OnlineFaultSession,
)
from robotactile.kernel.constants import LOGICAL_STEP_SECONDS
from robotactile.kernel.contracts import canonical_hash
from robotactile.kernel.fixtures import (
    make_synthetic_episode,
    make_synthetic_rest_references,
)
from robotactile.kernel.manifests import FaultManifest, Observability
from robotactile.noise_validation import validate_noise_evidence


def capture(op="T2_held_last_freeze", length=11):
    rest = make_synthetic_rest_references() if op.startswith("F") else None
    manifest = FaultManifest(
        op,
        3,
        71,
        0,
        40,
        ("left", "right"),
        Observability.BLIND,
        {
            "sample_period_s": LOGICAL_STEP_SECONDS,
            **({"temporal_schedule": "full_episode_v1"} if op.startswith("T") else {}),
            "dynamic_profile": "mechanism_driven_v1",
            **({"rest_reference_sha256": rest.sha256} if rest else {}),
        },
        severity_registry="optical_marker_v1",
    )
    clean = make_synthetic_episode(40)[:length]
    session = OnlineFaultSession(manifest, rest)
    for row in clean:
        session.deliver(row)
        assert (
            session.retained_temporal_source_count
            <= session.maximum_temporal_source_age + 1
        )
    final = session.finalize()
    return manifest, final


def episode(final):
    return EpisodeResult(
        "timeout",
        len(final.clean_records),
        0,
        0,
        None,
        final,
        (),
        (),
        (),
        None,
        (),
        retain_observations=True,
    ).to_dict()


@pytest.mark.parametrize(
    "op", ["T1_fixed_source_delay", "T2_held_last_freeze", "T3_inter_sensor_skew"]
)
def test_real_manifest_capture_prefix_and_json(op):
    manifest, short = capture(op, 7)
    _, long = capture(op, 30)
    assert short.validation.passed
    assert list(short.dynamic_trace) == list(long.dynamic_trace[:7])
    evidence = json.loads(json.dumps(episode(short)))["dynamic_evidence"]
    assert evidence["manifest_sha256"] == manifest.sha256
    assert evidence["clean_trace_sha256"] == short.clean_trace_sha256
    assert evidence["delivered_trace_sha256"] == short.delivered_trace_sha256
    assert evidence["physical_authenticity_verified"] is False
    body = {k: v for k, v in evidence.items() if k != "evidence_sha256"}
    assert evidence["evidence_sha256"] == canonical_hash(body)


def test_row_binding_and_state_tamper():
    _, final = capture()
    for field, value in [("clean_record_sha256", "a" * 64), ("step_index", 99)]:
        rows = deepcopy(final.dynamic_evidence()["rows"])
        rows[0][field] = value
        with pytest.raises(ValueError, match="binding"):
            replace(final, dynamic_trace=tuple(rows))
    rows = deepcopy(final.dynamic_evidence()["rows"])
    rows[0]["slots"]["left"]["source_time_s"] = 10.0
    with pytest.raises(ValueError, match="provenance"):
        replace(final, dynamic_trace=tuple(rows))


def test_clean_has_no_sidecar():
    session = IdentityDeliverySession()
    session.deliver(make_synthetic_episode(10)[0])
    final = session.finalize()
    assert final.dynamic_trace == ()
    assert final.dynamic_evidence() is None


def test_a2_censor_is_bound_without_resampling():
    manifest, final = capture("A2_frame_erasure", 1)
    assert final.validation.passed
    assert final.validation.metrics["a2_right_censored"] is True
    row = final.dynamic_trace[0]
    assert row["slots"]["left"]["payload_present"] is False
    assert row["slots"]["left"]["source_index"] is None
    assert manifest.stop_index == 40


def test_optical_diagnostics_are_sidecar_only():
    _, final = capture("F1_global_response_drift", 11)
    assert final.dynamic_trace[-1]["slots"]["left"]["optical"]
    assert not hasattr(final.delivered_records[-1].observation, "dynamic_evidence")
    json.dumps(episode(final))


def test_offline_dynamic_binding_and_tamper(monkeypatch):
    # Execution receipts are outside this test; retained observations and all
    # delivery/diagnostic hashes are real and validated by the production path.
    monkeypatch.setattr(
        "robotactile.noise_validation.validate_episode_receipt", lambda *a, **k: None
    )
    manifest, final = capture()
    obs = final.clean_records[0].observation
    document = {
        "condition": "T2",
        "context": {
            "episode_id": obs.episode_id,
            "task": obs.task,
            "initial_seed": obs.seed,
        },
        "episode": episode(final),
    }
    report = validate_noise_evidence(
        document, manifest=manifest, rest_reference_sha256=None
    )
    assert report["delivery_valid"]
    document["episode"]["dynamic_evidence"]["rows"][0]["slots"]["left"][
        "source_age_frames"
    ] = 99
    with pytest.raises(ValueError, match="hash/binding"):
        validate_noise_evidence(document, manifest=manifest, rest_reference_sha256=None)
