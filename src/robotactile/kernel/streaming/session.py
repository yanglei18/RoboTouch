"""Causal O(T) streaming engine for registered tactile faults."""

from __future__ import annotations

from typing import Any

from robotactile.kernel.constants import (
    OPTICAL_MARKER_REGISTRY_IDS,
    operator_requires_rest_reference,
)
from robotactile.kernel.contracts import (
    Array,
    EvaluationRecord,
    delivered_hash,
    thaw_value,
)
from robotactile.kernel.manifests import FaultManifest
from robotactile.kernel.operators import operator_family
from robotactile.kernel.optical.delivery import OpticalDelivery
from robotactile.kernel.rest_references import RestReferenceBundle
from robotactile.kernel.streaming.availability_context import (
    apply_availability,
    apply_context,
)
from robotactile.kernel.streaming.context_dynamics import ContextDynamics
from robotactile.kernel.streaming.fidelity import apply_fidelity
from robotactile.kernel.streaming.temporal import (
    apply_temporal,
    maximum_source_age,
)


class StreamingFaultSession:
    """Deliver exactly one immutable output for each consecutive clean input."""

    def __init__(
        self,
        manifest: FaultManifest,
        rest_references: RestReferenceBundle | None = None,
    ) -> None:
        if not isinstance(manifest, FaultManifest):
            raise TypeError("streaming session requires a FaultManifest")
        self._manifest = manifest
        self._manifest_sha256 = manifest.sha256
        self._manifest_dict = manifest.to_dict()
        self._rest_references = rest_references
        if operator_requires_rest_reference(
            manifest.operator_id,
            severity_registry=manifest.severity_registry,
            dynamic_profile=manifest.parameters.get("dynamic_profile"),
        ):
            if rest_references is None:
                raise ValueError(
                    "this operator requires a frozen rest-reference bundle"
                )
            if manifest.parameters["rest_reference_sha256"] != rest_references.sha256:
                raise ValueError(
                    "rest-reference bundle does not match the fault manifest"
                )
        self._family = operator_family(manifest.operator_id)
        self._processed_count = 0
        self._histories: dict[str, Array] = {}
        self._optical = (
            OpticalDelivery(manifest, rest_references)
            if manifest.severity_registry in OPTICAL_MARKER_REGISTRY_IDS
            and self._family == "fidelity"
            else None
        )
        self._previous_source_times: dict[str, float] = {}
        self._context = (
            ContextDynamics(manifest)
            if "context_dynamics" in manifest.parameters
            else None
        )
        self._source_records: dict[int, EvaluationRecord] = {}
        self._maximum_source_age = (
            maximum_source_age(manifest) if self._family == "temporal" else 0
        )
        self._affected_indices = _affected_indices(manifest)
        self._last_diagnostics: dict[str, Any] = {}

    @property
    def last_diagnostics(self) -> dict[str, Any]:
        """JSON-compatible evaluator sidecar; never part of model observations."""
        return thaw_value(self._last_diagnostics)

    @property
    def processed_count(self) -> int:
        """Return the number of records handled without prefix replay."""

        return self._processed_count

    @property
    def retained_source_count(self) -> int:
        """Return the bounded temporal cache size for diagnostics and tests."""

        return len(self._source_records)

    @property
    def maximum_source_age(self) -> int:
        """Return the largest registered temporal source age in frames."""

        return self._maximum_source_age

    def deliver_one(self, clean_record: EvaluationRecord) -> EvaluationRecord:
        """Apply the frozen operator to the next dense clean record."""

        if not isinstance(clean_record, EvaluationRecord):
            raise TypeError("streaming delivery requires an EvaluationRecord")
        if (
            self._manifest.sha256 != self._manifest_sha256
            or self._manifest.to_dict() != self._manifest_dict
        ):
            raise ValueError("fault manifest changed during streaming delivery")
        index = clean_record.observation.step_index
        if index != self._processed_count:
            raise ValueError("streaming records must start at zero and remain dense")
        if index == 0:
            self._validate_rest_calibration(clean_record)
        if (
            self._manifest.parameters.get("clock_basis") == "dense_observation_source_time"
            or self._manifest.severity_registry in OPTICAL_MARKER_REGISTRY_IDS
            and self._family == "temporal"
        ):
            self._validate_optical_cadence(clean_record)
        if self._family == "temporal":
            self._source_records[index] = clean_record
        if self._family == "availability":
            delivered = apply_availability(
                clean_record, self._manifest, self._affected_indices
            )
        elif self._family == "fidelity":
            delivered = (
                self._optical.deliver(clean_record)
                if self._optical is not None
                else apply_fidelity(
                    clean_record,
                    self._manifest,
                    self._rest_references,
                    self._histories,
                )
            )
        elif self._family == "temporal":
            delivered = apply_temporal(
                clean_record, self._manifest, self._lookup_source
            )
        elif self._family == "context":
            context_poses = (
                self._context.advance(clean_record)
                if self._context is not None
                else None
            )
            delivered = apply_context(
                clean_record,
                self._manifest,
                self._rest_references,
                self._affected_indices,
                context_poses,
                self._context.last_diagnostics if self._context is not None else None,
            )
        else:
            raise KeyError(f"unknown operator family: {self._family}")
        self._processed_count += 1
        if (
            "dynamic_profile" in self._manifest.parameters
            or "f4_area_profile" in self._manifest.parameters
        ):
            slots = {}
            optical = (
                self._optical.last_diagnostics if self._optical is not None else {}
            )
            for slot in self._manifest.sensor_slots:
                provenance = delivered.provenance_for(slot)
                sensor = delivered.observation.sensor(slot)
                slots[slot] = {
                    "source_index": provenance.source_index,
                    "source_time_s": provenance.source_time_s,
                    "physical_source_id": provenance.physical_source_id,
                    "payload_present": sensor.payload_present,
                    "active_fault": self._manifest.operator_id
                    in provenance.active_fault_ids,
                    "source_age_frames": None
                    if provenance.source_index is None
                    else index - provenance.source_index,
                    "optical": thaw_value(optical.get(slot, {})),
                    "context": thaw_value(self._context.last_diagnostics.get(slot, {}))
                    if self._context is not None
                    else {},
                }
            self._last_diagnostics = {
                "step_index": index,
                "manifest_sha256": self._manifest_sha256,
                "clean_record_sha256": delivered_hash(
                    clean_record.observation, clean_record.provenance
                ),
                "delivered_record_sha256": delivered_hash(
                    delivered.observation, delivered.provenance
                ),
                "window_active": self._manifest.active(index),
                "slots": slots,
                "event": self._event_diagnostics(index),
            }
        self._trim_source_cache(index)
        return delivered

    def _event_diagnostics(self, index: int) -> dict[str, Any]:
        parameters = self._manifest.parameters
        if "event_dynamics" not in parameters:
            return {}
        offset = index - self._manifest.start_index
        result = {
            "clock": "dense_delivery_index",
            "planned_stop_index": self._manifest.stop_index,
            "warmup_censored": offset in parameters.get("warmup_censored_offsets", ()),
            "planned_tail_censored_intervals": thaw_value(
                parameters.get("censored_intervals", ())
            ),
            "actual_termination_policy": "execute_planned_prefix_without_resampling",
        }
        schedule = parameters.get(
            "lag_frames_schedule", parameters.get("skew_frames_schedule", ())
        )
        if 0 <= offset < len(schedule):
            result["requested_source_age_frames"] = schedule[offset]
        return result

    def _validate_optical_cadence(self, record: EvaluationRecord) -> None:
        import math

        period = float(self._manifest.parameters["sample_period_s"])
        for slot in self._manifest.sensor_slots:
            time_s = record.provenance_for(slot).source_time_s
            if time_s is None or not math.isfinite(time_s):
                raise ValueError(
                    "temporal optical profile requires finite source timestamps"
                )
            previous = self._previous_source_times.get(slot)
            if previous is not None and not math.isclose(
                time_s - previous, period, rel_tol=1e-5, abs_tol=1e-8
            ):
                raise ValueError(
                    "source cadence disagrees with sample_period_s; respecify the schedule"
                )
            self._previous_source_times[slot] = time_s

    def _validate_rest_calibration(self, clean_record: EvaluationRecord) -> None:
        if (
            not operator_requires_rest_reference(
                self._manifest.operator_id,
                severity_registry=self._manifest.severity_registry,
                dynamic_profile=self._manifest.parameters.get("dynamic_profile"),
            )
            or self._rest_references is None
        ):
            return
        for slot_id in self._manifest.sensor_slots:
            if (
                clean_record.provenance_for(slot_id).calibration_sha256
                != self._rest_references.calibration_sha256[slot_id]
            ):
                raise ValueError(
                    "rest-reference calibration does not match the clean episode"
                )

    def _lookup_source(self, source_index: int) -> EvaluationRecord:
        try:
            return self._source_records[source_index]
        except KeyError as error:
            raise ValueError(
                f"temporal source {source_index} is outside the retained causal history"
            ) from error

    def _trim_source_cache(self, current_index: int) -> None:
        if self._family != "temporal":
            return
        oldest_required = current_index - self._maximum_source_age
        expired = tuple(
            index for index in self._source_records if index < oldest_required
        )
        for index in expired:
            del self._source_records[index]


def _affected_indices(manifest: FaultManifest) -> frozenset[int]:
    schedule_key: str | None = None
    if manifest.operator_id in {"A1_stream_absence", "C1_sensor_identity_misrouting"}:
        schedule_key = "affected_offsets"
    elif manifest.operator_id == "A2_frame_erasure":
        schedule_key = "erased_offsets"
    if schedule_key is None:
        return frozenset()
    raw: Any = manifest.parameters[schedule_key]
    return frozenset(manifest.start_index + int(offset) for offset in raw)
