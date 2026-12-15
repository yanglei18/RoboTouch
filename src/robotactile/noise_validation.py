"""Offline fault validation of retained delivery, without model/injector replay.

This checks consistency with a caller-selected frozen contract, not recorder
authenticity, physical calibration, neural consumption, or task success.
"""

from __future__ import annotations

from robotactile.evaluation import validate_episode_receipt
from robotactile.kernel.closed_loop.delivery import (
    DeliveryFinalization,
    IdentityDeliverySession,
)
from robotactile.kernel.closed_loop.validation import validate_online_delivery
from robotactile.kernel.constants import operator_requires_rest_reference
from robotactile.kernel.contracts import canonical_hash, thaw_value
from robotactile.kernel.manifests import FaultManifest
from robotactile.observation_archive import (
    evaluation_from_metadata,
    read_observation_evidence,
    rest_reference_from_dict,
)


def validate_noise_evidence(
    document: dict,
    *,
    manifest: FaultManifest | None,
    rest_reference_sha256: str | None,
) -> dict:
    """Check a complete condition using explicit trusted manifest/reference hashes.

    Structural/binding errors raise; operator mismatches return delivery_valid=False
    with the independent validator's failure codes. Existing runtime rejection
    (including insufficient fault delivery) remains a rejection. Counts and
    validity must never be interpreted as scientific exposure or eligibility.
    """
    if manifest is not None and type(manifest) is not FaultManifest:
        raise TypeError("an explicit FaultManifest or None for Clean is required")
    episode = document["episode"]
    expected_manifest = None if manifest is None else manifest.sha256
    if episode.get("manifest_sha256") != expected_manifest or (
        (document.get("condition") == "Clean") != (manifest is None)
    ):
        raise ValueError("condition differs from the selected frozen manifest")
    validate_episode_receipt(
        document, require_clean=manifest is None, require_cleanup=False
    )
    observations = read_observation_evidence(document)
    metadata = episode["observation_evidence"].get("evaluation", {})
    if metadata.get("schema") != "robotactile.delivery-evidence.v1":
        raise ValueError(
            "complete evaluator metadata required; old archives cannot be upgraded"
        )
    rest = rest_reference_from_dict(metadata["rest_references"])
    if (rest.sha256 if rest else None) != rest_reference_sha256:
        raise ValueError("rest reference differs from the frozen reference hash")
    records = {}
    for label, stream in observations.items():
        rows = metadata.get(label)
        if not isinstance(rows, list) or len(rows) != len(stream):
            raise ValueError(f"incomplete {label} evaluator metadata")
        records[label] = tuple(
            evaluation_from_metadata(obs, row)
            for obs, row in zip(stream, rows, strict=True)
        )
    clean, delivered = records["clean"], records["delivered"]
    # Reuse the identity stream's causality/identity gate; no fault is applied.
    identity = IdentityDeliverySession()
    for record in clean:
        identity.deliver(record)
    # The final DeliveryFinalization below independently checks both retained
    # streams, their nonempty shape, record hashes and trace hashes. Finalizing
    # an additional clean->clean session here only rehashes that same stream
    # several times and discards the result; no additional evidence is checked.
    if manifest is not None and operator_requires_rest_reference(
        manifest.operator_id,
        severity_registry=manifest.severity_registry,
        dynamic_profile=manifest.parameters.get("dynamic_profile"),
    ):
        if rest is None or manifest.parameters["rest_reference_sha256"] != rest.sha256:
            raise ValueError("fault manifest requires its frozen rest reference")
        if any(
            record.provenance_for(slot).calibration_sha256
            != rest.calibration_sha256[slot]
            for record in clean
            for slot in manifest.sensor_slots
        ):
            raise ValueError("rest reference calibration differs from the clean stream")
    report = (
        validate_online_delivery(clean, delivered, manifest, rest)
        if manifest is not None
        else None
    )
    # Compare retained hashes, never repair them using freshly computed values.
    dynamic = episode.get("dynamic_evidence")
    if (
        manifest is not None
        and ("dynamic_profile" in manifest.parameters or "f4_area_profile" in manifest.parameters)
        and dynamic is None
    ):
        raise ValueError("dynamic manifest requires retained diagnostic evidence")
    if dynamic is not None:
        if manifest is None or not (
            "dynamic_profile" in manifest.parameters or "f4_area_profile" in manifest.parameters
        ):
            raise ValueError("dynamic evidence requires its dynamic manifest")
        for row in dynamic.get("rows", []):
            if set(row.get("slots", {})) != set(manifest.sensor_slots) or row.get(
                "window_active"
            ) != manifest.active(row["step_index"]):
                raise ValueError("dynamic diagnostic scope/window mismatch")
        body = {
            key: value for key, value in dynamic.items() if key != "evidence_sha256"
        }
        if (
            dynamic.get("schema") != "robotactile.dynamic-evidence.v1"
            or dynamic.get("evidence_sha256") != canonical_hash(body)
            or dynamic.get("manifest_sha256") != expected_manifest
            or dynamic.get("clean_trace_sha256") != episode["clean_trace_sha256"]
            or dynamic.get("delivered_trace_sha256")
            != episode["delivered_trace_sha256"]
        ):
            raise ValueError("dynamic evidence hash/binding mismatch")
    final = DeliveryFinalization(
        clean,
        delivered,
        report,
        episode["clean_trace_sha256"],
        episode["delivered_trace_sha256"],
        expected_manifest,
        tuple(dynamic["rows"]) if dynamic is not None else (),
    )
    if dynamic is not None and final.dynamic_evidence() != dynamic:
        raise ValueError("dynamic evidence envelope mismatch")
    return {
        "schema": "robotactile.noise-validation.v1",
        "scope": "clean_to_delivered_observation",
        "delivery_valid": report is None or report.passed,
        "failure_codes": list(report.failure_codes) if report else [],
        "failures": list(report.failures) if report else [],
        "metrics": thaw_value(report.metrics) if report else {},
        "observation_count": len(clean),
        "active_observations": sum(
            any(p.active_fault_ids for p in record.provenance) for record in delivered
        ),
        "changed_observations": sum(
            canonical_hash(c.observation) != canonical_hash(d.observation)
            for c, d in zip(clean, delivered, strict=True)
        ),
        "manifest_sha256": expected_manifest,
        "rest_reference_sha256": rest_reference_sha256,
        "scientific_exposure_verified": False,
        "neural_consumption_verified": False,
        "physical_reference_verified": False,
    }
