"""Build existing optical records from arrays without inventing provenance.

This helper is for synchronous, clean left/right uint8 RGB observations. Native
asynchronous/absent streams require their explicit SensorObservation/provenance
records. No resizing, casting, phase detection or missing-input filling occurs.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass

from robotactile.kernel.contracts import (
    Array,
    ContactPhase,
    EvaluationRecord,
    ObservationRecord,
    SensorObservation,
    SensorProvenance,
    array_sha256,
    build_evaluation_record,
)
from robotactile.protocol import require_sha256


@dataclass(frozen=True)
class OpticalSensor:
    """Actual source/calibration identity, or explicitly synthetic example values."""

    physical_source_id: str
    frame_id: str
    calibration_id: str
    calibration_sha256: str

    def __post_init__(self) -> None:
        for value in (self.physical_source_id, self.frame_id, self.calibration_id):
            if not isinstance(value, str) or not value.strip():
                raise ValueError("sensor identity fields must be nonempty strings")
        require_sha256(self.calibration_sha256)


def optical_record(
    *,
    episode_id: str,
    task: str,
    seed: int,
    index: int,
    time_s: float,
    tactile: Mapping[str, Array],
    sensors: Mapping[str, OpticalSensor],
    phases: Mapping[str, ContactPhase],
    vision: Mapping[str, Array],
    proprio: Array,
) -> EvaluationRecord:
    """Pack paired clean arrays and explicit metadata into the canonical record.

    Source index/time equal delivery index/time under this helper's synchronous
    contract. ``phases`` must come from the evaluator, not the policy or this helper.
    For fault-only exploration callers may explicitly supply empty vision/proprio;
    that does not attest a valid model input or a formal benchmark observation.
    """
    for name, values in (
        ("tactile", tactile),
        ("sensors", sensors),
        ("phases", phases),
    ):
        if set(values) != {"left", "right"}:
            raise ValueError(f"{name} must exactly cover left and right")
    if not all(isinstance(v, str) and v.strip() for v in (episode_id, task)):
        raise ValueError("episode_id and task must be nonempty strings")
    observations, provenance = [], []
    for slot in ("left", "right"):
        sensor, payload, phase = sensors[slot], tactile[slot], phases[slot]
        if not isinstance(sensor, OpticalSensor) or not isinstance(phase, ContactPhase):
            raise TypeError("explicit OpticalSensor and ContactPhase required")
        if payload is None:
            raise ValueError("clean paired input cannot omit a tactile payload")
        observation = SensorObservation(
            slot,
            payload,
            True,
            True,
            index,
            time_s,
            None,
            sensor.frame_id,
            sensor.calibration_id,
        )
        observations.append(observation)
        provenance.append(
            SensorProvenance(
                slot,
                sensor.physical_source_id,
                index,
                time_s,
                array_sha256(observation.payload),
                sensor.calibration_sha256,
                phase,
            )
        )
    return build_evaluation_record(
        ObservationRecord(
            episode_id, task, seed, index, tuple(observations), vision, proprio
        ),
        tuple(provenance),
    )
