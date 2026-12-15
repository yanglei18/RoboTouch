"""Independent NumPy reference for the unbatched UniVTAC ACT adapter inputs.

This profile ends at the adapter/runtime boundary. It does not certify a real
checkpoint's internal batching, qpos normalization, or causal use of tensors.
"""

from __future__ import annotations

from pathlib import Path

import numpy as np

from robotactile.artifacts import Validation, read_json
from robotactile.evaluation import validate_condition_receipt
from robotactile.input_validation import validate_input_evidence
from robotactile.kernel.contracts import ObservationRecord
from robotactile.protocol import FrozenProtocol
from robotactile.results import ExecutionBinding

ACT_INPUT_PROFILE = "univtac-act-adapter-input-v1"
ACT_INPUT_ATOL = 2e-6


def _weights(length: int) -> np.ndarray:
    """Half-pixel centers with clipped, renormalized triangular AA support."""
    ratio = length / 256.0
    centers = (np.arange(256, dtype=np.float64) + 0.5) * ratio - 0.5
    distances = np.abs(centers[:, None] - np.arange(length)[None, :])
    weights = np.maximum(1.0 - distances / max(1.0, ratio), 0.0)
    return weights / weights.sum(axis=1, keepdims=True)


def _image(value: object, name: str, *, normalize: bool) -> np.ndarray:
    if not isinstance(value, np.ndarray) or value.dtype != np.dtype("uint8"):
        raise TypeError(f"{name} must be uint8 RGB")
    if value.ndim != 3 or value.shape[2] != 3 or min(value.shape[:2]) < 1:
        raise ValueError(f"{name} must be nonempty HWC RGB")
    if not value.flags.c_contiguous:
        raise ValueError(f"{name} must be C contiguous")
    rgb = value.astype(np.float64) / 255.0
    # Distinct implementation: broadcasted dense weights and two tensor products,
    # all computed in float64, without calling any production preprocessing.
    rows = np.tensordot(_weights(value.shape[0]), rgb, axes=(1, 0))
    resized = np.tensordot(rows, _weights(value.shape[1]).T, axes=(1, 0))
    chw = resized.transpose(1, 0, 2)
    if normalize:
        mean = np.array([0.485, 0.456, 0.406], dtype=np.float64)[:, None, None]
        std = np.array([0.229, 0.224, 0.225], dtype=np.float64)[:, None, None]
        chw = (chw - mean) / std
    return np.ascontiguousarray(chw, dtype=np.float32)


def expected_act_inputs(observation: ObservationRecord) -> dict[str, np.ndarray]:
    """Recompute complete UNIVTAC inputs; missing or incompatible data rejects."""
    if type(observation) is not ObservationRecord:
        raise TypeError("expected an ObservationRecord")
    qpos = observation.proprio
    if qpos.dtype != np.dtype("float32"):
        raise TypeError("ACT qpos must be native float32")
    if qpos.shape != (8,) or not np.isfinite(qpos).all():
        raise ValueError("ACT qpos must be finite shape (8,)")
    if "top" not in observation.vision:
        raise ValueError("ACT requires the top camera")
    result = {
        "cam_high": _image(observation.vision["top"], "top", normalize=True),
        "qpos": np.array(qpos, dtype=np.float32, copy=True, order="C"),
    }
    for slot, name in (("left", "tac_left"), ("right", "tac_right")):
        sensor = observation.sensor(slot)
        if not sensor.payload_present or sensor.payload is None:
            raise ValueError(f"ACT requires {slot} tactile payload")
        result[name] = _image(sensor.payload, slot, normalize=False)
    return result


def validate_act_input_attempt(
    protocol: FrozenProtocol, binding: ExecutionBinding, payload: Path
) -> Validation:
    """Offline publication gate for this explicitly declared adapter profile.

    Adds observation-to-forward checks without promoting the base receipt's
    eligibility, exposure, or boundary level. It cannot certify a checkpoint,
    raw fault implementation, physical success predicate, or GPU cleanup.
    """
    profile = protocol.document["semantics"].get("input_validation")
    if (
        not isinstance(profile, dict)
        or set(profile) != {"profile", "module"}
        or profile["profile"] != ACT_INPUT_PROFILE
        or not isinstance(profile["module"], str)
        or not profile["module"].strip()
    ):
        raise ValueError("explicit ACT input validation profile and module required")
    results = []
    for condition in protocol.document["conditions"]:
        document = read_json(payload / f"{condition}.json", max_bytes=64 * 1024**2)
        result = validate_condition_receipt(protocol, binding, condition, document)
        if result.execution != "unsupported":
            if not result.score_eligible or result.execution != "completed":
                raise ValueError(f"{condition}: complete eligible episode required")
            validate_input_evidence(
                document,
                module=profile["module"],
                expected_inputs=expected_act_inputs,
                atol=ACT_INPUT_ATOL,
            )
        results.append(result)
    return Validation(tuple(results))
