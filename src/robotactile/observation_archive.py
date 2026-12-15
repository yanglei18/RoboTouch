"""Portable raw-byte archives of complete policy-visible observations."""

from __future__ import annotations

import base64
import json
import math
from collections.abc import Mapping
from dataclasses import fields

import numpy as np

from robotactile.kernel.contracts import (
    ContactPhase,
    EvaluationRecord,
    ObservationRecord,
    SensorObservation,
    SensorProvenance,
    array_sha256,
    build_evaluation_record,
    canonical_hash,
    canonical_json,
)
from robotactile.kernel.rest_references import FrozenPayload, RestReferenceBundle

SCHEMA = "robotactile.observation-archive.v1"
_OBSERVATION_FIELDS = "episode_id task seed step_index tactile vision proprio"
_SENSOR_FIELDS = (
    "slot_id payload payload_present declared_validity delivery_index "
    "delivery_time_s visible_source_time_s frame_id calibration_id"
)


def _object(value: object, fields: str) -> Mapping:
    if not isinstance(value, Mapping) or set(value) != set(fields.split()):
        raise ValueError("invalid observation archive fields")
    return value


def _text(value: object) -> str:
    if not isinstance(value, str):
        raise TypeError("observation metadata must be text")
    return value


def _dtype(value: object) -> np.dtype:
    if not isinstance(value, str):
        raise TypeError("array dtype must be text")
    dtype = np.dtype(value)
    supported = {
        "b": {1},
        "i": {1, 2, 4, 8},
        "u": {1, 2, 4, 8},
        "f": {2, 4, 8},
        "c": {8, 16},
    }
    if (
        dtype.fields is not None
        or dtype.subdtype is not None
        or dtype.itemsize not in supported.get(dtype.kind, set())
        or dtype.str != value
    ):
        raise ValueError("unsupported or noncanonical array dtype")
    return dtype


def _array_to_dict(value: np.ndarray) -> dict:
    _dtype(value.dtype.str)
    return {
        "dtype": value.dtype.str,
        "shape": list(value.shape),
        "payload_base64": base64.b64encode(value.tobytes(order="C")).decode("ascii"),
        "sha256": array_sha256(value),
    }


def _array_from_dict(value: object) -> np.ndarray:
    row = _object(value, "dtype shape payload_base64 sha256")
    dtype = _dtype(row["dtype"])
    shape = row["shape"]
    if not isinstance(shape, list) or any(type(n) is not int or n < 0 for n in shape):
        raise ValueError("array shape must be a list of nonnegative integers")
    encoded = row["payload_base64"]
    if not isinstance(encoded, str):
        raise TypeError("array payload must be base64 text")
    raw = base64.b64decode(encoded, validate=True)
    if math.prod(shape) * dtype.itemsize != len(raw):
        raise ValueError("array payload byte length does not match shape and dtype")
    array = np.frombuffer(raw, dtype=dtype).reshape(tuple(shape))
    if array_sha256(array) != row["sha256"]:
        raise ValueError("array hash mismatch")
    return array


def _sensor_to_dict(sensor: SensorObservation) -> dict:
    return {
        "slot_id": sensor.slot_id,
        "payload": _array_to_dict(sensor.payload)
        if sensor.payload is not None
        else None,
        "payload_present": sensor.payload_present,
        "declared_validity": sensor.declared_validity,
        "delivery_index": sensor.delivery_index,
        "delivery_time_s": sensor.delivery_time_s,
        "visible_source_time_s": sensor.visible_source_time_s,
        "frame_id": sensor.frame_id,
        "calibration_id": sensor.calibration_id,
    }


def _sensor_from_dict(value: object) -> SensorObservation:
    row = _object(value, _SENSOR_FIELDS)
    if type(row["payload_present"]) is not bool or (
        row["declared_validity"] is not None
        and type(row["declared_validity"]) is not bool
    ):
        raise TypeError("sensor presence/validity must be boolean or optional validity")
    return SensorObservation(
        slot_id=_text(row["slot_id"]),
        payload=_array_from_dict(row["payload"])
        if row["payload"] is not None
        else None,
        payload_present=row["payload_present"],
        declared_validity=row["declared_validity"],
        delivery_index=row["delivery_index"],
        delivery_time_s=row["delivery_time_s"],
        visible_source_time_s=row["visible_source_time_s"],
        frame_id=_text(row["frame_id"]),
        calibration_id=_text(row["calibration_id"]),
    )


def observation_to_dict(obs: ObservationRecord) -> dict:
    """Retain every observation field, array dtype, shape and logical raw bytes."""
    if type(obs) is not ObservationRecord:
        raise TypeError("expected an ObservationRecord")
    return {
        "schema": SCHEMA,
        "sha256": canonical_hash(obs),
        "observation": {
            "episode_id": obs.episode_id,
            "task": obs.task,
            "seed": obs.seed,
            "step_index": obs.step_index,
            "tactile": [_sensor_to_dict(sensor) for sensor in obs.tactile],
            "vision": {key: _array_to_dict(value) for key, value in obs.vision.items()},
            "proprio": _array_to_dict(obs.proprio),
        },
    }


def observation_from_dict(document: object) -> ObservationRecord:
    """Validate bytes and full metadata, then restore the immutable contract."""
    return _read_observation(document)[0]


def _read_observation(document: object) -> tuple[ObservationRecord, str]:
    """Return the decoded observation and its freshly computed, checked hash."""
    archive = _object(document, "schema sha256 observation")
    if archive["schema"] != SCHEMA:
        raise ValueError("unsupported observation archive schema")
    row = _object(archive["observation"], _OBSERVATION_FIELDS)
    if not isinstance(row["tactile"], list):
        raise TypeError("tactile must be an ordered list")
    vision = row["vision"]
    if not isinstance(vision, Mapping) or any(
        not isinstance(key, str) for key in vision
    ):
        raise TypeError("vision must map text keys to arrays")
    observation = ObservationRecord(
        episode_id=_text(row["episode_id"]),
        task=_text(row["task"]),
        seed=row["seed"],
        step_index=row["step_index"],
        tactile=tuple(_sensor_from_dict(sensor) for sensor in row["tactile"]),
        vision={key: _array_from_dict(value) for key, value in vision.items()},
        proprio=_array_from_dict(row["proprio"]),
    )
    digest = canonical_hash(observation)
    if digest != archive["sha256"]:
        raise ValueError("observation hash mismatch")
    return observation, digest


def evaluation_metadata_to_dict(record: EvaluationRecord) -> dict:
    """Archive evaluator-only metadata without duplicating observation arrays."""
    return {
        "provenance": json.loads(canonical_json(record.provenance)),
        "clean_record_sha256": record.clean_record_sha256,
        "delivered_record_sha256": record.delivered_record_sha256,
    }


def evaluation_from_metadata(
    observation: ObservationRecord, document: object
) -> EvaluationRecord:
    row = _object(document, "provenance clean_record_sha256 delivered_record_sha256")
    if not isinstance(row["provenance"], list):
        raise TypeError("provenance must be an ordered list")
    provenance = []
    for value in row["provenance"]:
        item = dict(_object(value, " ".join(f.name for f in fields(SensorProvenance))))
        active = item["active_fault_ids"]
        if not isinstance(active, list) or any(type(v) is not str for v in active):
            raise TypeError("active fault identifiers must be a list of text")
        item["phase"] = ContactPhase(item["phase"])
        provenance.append(SensorProvenance(**item))
    record = build_evaluation_record(
        observation, tuple(provenance), row["clean_record_sha256"]
    )
    if (
        record.clean_record_sha256 != row["clean_record_sha256"]
        or record.delivered_record_sha256 != row["delivered_record_sha256"]
    ):
        raise ValueError("evaluation record hash mismatch")
    return record


def rest_reference_to_dict(bundle: RestReferenceBundle | None) -> dict | None:
    """Use the existing immutable reference contract, including its raw payloads."""
    return None if bundle is None else json.loads(canonical_json(bundle))


def rest_reference_from_dict(document: object) -> RestReferenceBundle | None:
    if document is None:
        return None
    row = dict(_object(document, " ".join(f.name for f in fields(RestReferenceBundle))))
    payloads = _object(row["payloads"], "left right")
    row["payloads"] = {
        slot: FrozenPayload(**dict(_object(value, "dtype shape data_hex"))).to_array()
        for slot, value in payloads.items()
    }
    # Reconstruct through the normal uint8/HWC validation, not unchecked payloads.
    bundle = RestReferenceBundle(**row)
    if rest_reference_to_dict(bundle) != document:
        raise ValueError("noncanonical rest reference archive")
    return bundle


def read_observation_evidence(document: dict) -> dict[str, list[ObservationRecord]]:
    """Restore complete streams bound to an already validated episode receipt."""
    from robotactile.evaluation import source_sampling_factor

    episode, context = document["episode"], document["context"]
    factor = source_sampling_factor(episode, document["reset"])
    archive = episode.get("observation_evidence", {})
    expected_scope = (
        "complete_source_delivery_with_policy_boundary_receipts"
        if factor != 1 else "complete_model_visible_delivery"
    )
    if (
        archive.get("schema") != "robotactile.observation-evidence.v1"
        or archive.get("scope") != expected_scope
    ):
        raise ValueError("complete observation evidence required")
    if factor != 1 and episode["observation_count"] != episode["action_count"] * 6 + 1:
        raise ValueError("independent source archive coverage mismatch")
    streams = {}
    hashes = {}
    for label in ("clean", "delivered"):
        rows = archive.get(label)
        if not isinstance(rows, list) or len(rows) != episode["observation_count"]:
            raise ValueError(f"incomplete {label} observation stream")
        observations = []
        digests = []
        for index, row in enumerate(rows):
            obs, digest = _read_observation(row)
            if (obs.episode_id, obs.task, obs.seed, obs.step_index) != (
                context["episode_id"],
                context["task"],
                context["initial_seed"],
                index,
            ):
                raise ValueError(f"foreign or reordered {label} observation")
            if factor != 1:
                for sensor in obs.tactile:
                    if (
                        sensor.delivery_index != index
                        or not math.isclose(
                            sensor.delivery_time_s, index / 60,
                            rel_tol=0, abs_tol=1e-8,
                        )
                    ):
                        raise ValueError("independent source archive clock mismatch")
            observations.append(obs)
            digests.append(digest)
        streams[label] = observations
        # Reuse only the hash computed from these decoded bytes immediately
        # above, not a recorder claim or a cross-call cache. Downstream record,
        # trace, provenance and operator validators still run independently.
        hashes[label] = digests
    if document.get("condition") == "Clean" and hashes["clean"] != hashes["delivered"]:
        raise ValueError("Clean observation stream was modified")
    for receipt in episode["inputs"]:
        index = receipt["observation_index"]
        for label in streams:
            if hashes[label][index] != receipt[f"{label}_observation_sha256"]:
                raise ValueError(f"{label} observation does not match query receipt")
    for commit in episode["commits"]:
        if [hashes["delivered"][i] for i in commit["observation_indices"]] != commit[
            "observation_sha256"
        ]:
            raise ValueError("delivered observation does not match action commit")
    if factor != 1:
        executions = episode.get("backend_evidence", {}).get("executions")
        if not isinstance(executions, list):
            raise ValueError("independent source archive requires backend evidence")
        seen = []
        for execution in executions:
            for transition in execution["transitions"]:
                samples = transition.get("source_observations")
                if not isinstance(samples, list) or len(samples) != 5:
                    raise ValueError("incomplete archived source transition")
                for sample in samples:
                    index = sample["observation_index"]
                    if (
                        type(index) is not int
                        or not 0 < index < len(hashes["clean"])
                        or hashes["clean"][index] != sample["clean_observation_sha256"]
                    ):
                        raise ValueError("source observation differs from backend evidence")
                    seen.append(index)
        if seen != [i for i in range(1, episode["observation_count"]) if i % 6]:
            raise ValueError("source archive has missing or reordered internal samples")
    return streams
