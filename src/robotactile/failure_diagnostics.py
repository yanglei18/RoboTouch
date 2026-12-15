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
        label = "多类验证证据异常"
        reason = "前提样本、工件或其他验证异常同时存在；需按条件查看，不能统一归因于物理未接触或算子实现错误。"
    elif missing:
        category = "noise_prerequisite_missing"
        label = "noise 前提证据不足"
        reason = "记录缺少算子要求的接触、局部光学响应、卸载或高载荷等见证；应另查 sensor 输入。外层签名失败不证明实现错误，也不证明全程未接触。"
        if "no_contact_phase" in evidence_categories:
            category = "no_contact_phase"
            label = "未记录 contact phase"
            reason = "同一条件记录的 contact phase 样本为 0；仅说明阶段标记中缺少接触见证，真实物理未接触尚未证实。"
        elif "insufficient_local_optical_response" in evidence_categories:
            category = "insufficient_local_optical_response"
            label = "局部光学响应见证不足"
            reason = "验证器未获得要求的局部光学响应样本；不能据此认定真实物理未接触，也不能确认算子实现错误。"
        elif "no_above_knee_response" in evidence_categories:
            category = "no_above_knee_response"
            label = "缺少 above-knee 响应见证"
            reason = "验证器未获得超过 knee 的光学响应样本；不能据此认定真实物理载荷不足或算子实现错误。"
    elif artifacts:
        category = "artifact_missing"
        label = "验证工件缺失"
        reason = "明确记录了条件工件缺失；不能据此推断 sensor 输入或算子实现状态。"
    elif observed & _SPECIFIC_MISMATCHES:
        category = "implementation_inconsistency"
        label = "实现或投递约束不一致（待定位）"
        reason = "存在具体的签名、来源、空间保持或调度约束失败；需结合工件定位原因，尚不能确认代码实现错误。"
    elif observed == {"OPERATOR_SIGNATURE_MISMATCH"}:
        category = "unknown"
        label = "签名不匹配，原因未确定"
        reason = "验证器报告签名不匹配，但失败码不足以区分物理响应不足与实现或投递异常。"
    else:
        category = "unknown"
        label = "失败原因证据不足"
        reason = "现有失败码不足以确定物理前提是否满足或是否存在实现错误；无可见签名本身不能证明未接触。"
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
