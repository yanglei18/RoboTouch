"""Explain noise-validation failures without changing acceptance or retries."""

from collections.abc import Iterable


_MISSING_PREREQUISITES = frozenset(
    {
        "NO_CONTACT_SAMPLE",
        "NO_LOCAL_CONTACT_RESPONSE",
        "NO_LOCAL_UNLOADING_SAMPLE",
        "NO_RELEASE_SAMPLE",
        "NO_ABOVE_KNEE_SAMPLE",
        "NO_FIXED_PLATEAU_SAMPLE",
        "NO_CLEAN_TACTILE_CONTENT",
        "NO_CLEAN_TACTILE_SIGNAL",
        "F7_NO_DETAIL_SAMPLE",
    }
)
_SUMMARY_CODES = frozenset(
    {"OPERATOR_SIGNATURE_MISMATCH", "SIGNATURE_NOT_DELIVERED", "INACTIVE_OPERATOR"}
)
_MISSING_ARTIFACTS = frozenset({"condition_artifact_missing"})
_SPECIFIC_MISMATCHES = frozenset(
    {
        "MARKER_IDENTITY_CHANGED",
        "OUTSIDE_SUPPORT_CHANGED",
        "FIXED_RESPONSE_IDENTITY_MISMATCH",
        "SOURCE_INDEX_MISMATCH",
        "SOURCE_TIME_MISMATCH",
        "SOURCE_PAYLOAD_MISMATCH",
        "SOURCE_IDENTITY_MISMATCH",
        "F5_SOURCE_MAP_OUT_OF_BOUNDS",
        "F5_SOURCE_MAP_FOLD",
        "NATIVE_FOOTPRINT_VIOLATION",
        "FREEZE_NOT_HELD",
        "CALIBRATION_PROVENANCE_UNCHANGED",
        "EVENT_SCHEDULE_INVALID",
    }
)


def classify_noise_failure(
    codes: Iterable[str], *, contact_phase_samples: int | None = None,
) -> dict[str, object]:
    """Classify recorded codes, never infer contact absence or a code defect.

    The outer signature mismatch is also emitted when a required witness is
    absent. Only an explicit prerequisite code supports that interpretation;
    an unrecognized additional code must not be hidden by it. Contact phase
    counts must come from the same attempt and condition as the recorded codes;
    absent optical energy (NO_CONTACT_SAMPLE) alone is not a phase observation.
    """
    normalized = sorted({code for code in codes if isinstance(code, str) and code})
    observed = set(normalized)
    missing = observed & _MISSING_PREREQUISITES
    artifacts = observed & _MISSING_ARTIFACTS
    additional = observed - _MISSING_PREREQUISITES - _SUMMARY_CODES - _MISSING_ARTIFACTS
    phase_known = type(contact_phase_samples) is int and contact_phase_samples >= 0
    evidence_categories = []
    if missing and phase_known and contact_phase_samples == 0:
        evidence_categories.append("no_contact_phase")
    if "NO_LOCAL_CONTACT_RESPONSE" in observed:
        evidence_categories.append("insufficient_local_optical_response")
    if "NO_ABOVE_KNEE_SAMPLE" in observed:
        evidence_categories.append("no_above_knee_response")
    missing_evidence = sorted(missing | artifacts)
    if missing and not phase_known:
        missing_evidence.append("contact_phase_samples")
    if (missing and (additional or artifacts)) or (artifacts and additional):
        category = "mixed_failure"
        label = "Multiple validation issues"
        reason = "Several issues affect prerequisite samples, artifacts, or other checks. Review each condition before attributing failures to a lack of physical contact or an operator bug."
    elif missing:
        category = "noise_prerequisite_missing"
        label = "Insufficient evidence for fault prerequisites"
        reason = "The record lacks required evidence of contact, local optical response, unloading, or high load. Check sensor inputs separately. A failed signature check alone establishes neither an implementation error nor a lack of contact throughout the episode."
        if "no_contact_phase" in evidence_categories:
            category = "no_contact_phase"
            label = "No contact phase recorded"
            reason = "This condition has zero samples labeled as contact. The phase labels alone cannot establish whether physical contact occurred."
        elif "insufficient_local_optical_response" in evidence_categories:
            category = "insufficient_local_optical_response"
            label = "Insufficient evidence of local optical response"
            reason = "The validator did not receive the required local optical response samples. It cannot determine whether contact was absent or the operator was implemented incorrectly."
        elif "no_above_knee_response" in evidence_categories:
            category = "no_above_knee_response"
            label = "No evidence of an above-knee response"
            reason = "The validator found no optical response samples above the knee. This alone cannot establish insufficient physical load or an operator bug."
    elif artifacts:
        category = "artifact_missing"
        label = "Missing validation artifacts"
        reason = "The record explicitly flags missing condition artifacts. Sensor input and operator implementation status remain unknown."
    elif observed & _SPECIFIC_MISMATCHES:
        category = "implementation_inconsistency"
        label = "Implementation or delivery constraint violation under investigation"
        reason = "A signature, provenance, spatial preservation, or scheduling check failed. Inspect the artifacts to identify the cause before attributing the failure to code."
    elif observed == {"OPERATOR_SIGNATURE_MISMATCH"}:
        category = "unknown"
        label = "Signature mismatch of unknown origin"
        reason = "The validator reported a signature mismatch. The failure codes cannot distinguish a weak physical response from an implementation or delivery issue."
    else:
        category = "unknown"
        label = "Insufficient evidence to identify the cause"
        reason = "The failure codes cannot establish whether physical prerequisites were met or whether the implementation is faulty. A missing signature alone does not rule out contact."
    return {
        "category": category,
        "label": label,
        "reason": reason,
        "validation_codes": normalized,
        "evidence_categories": evidence_categories,
        "missing_evidence": missing_evidence,
        "contact_phase_samples": contact_phase_samples if phase_known else None,
        "physical_attribution_confirmed": False,
        "noise_prerequisites": "missing_required_witness" if missing else "unknown",
        "physical_exposure": "unknown",
        "implementation_error_confirmed": False,
    }
