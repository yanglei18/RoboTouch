"""Offline observation-to-forward comparison, independent of inference code.

A trusted caller supplies the input reference and selected module. This validates
one selected completed forward per query; it does not replay the fault operator,
authenticate the recorder, establish causal use, or decide task success.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Mapping
from dataclasses import fields

import numpy as np

from robotactile.evaluation import validate_episode_receipt
from robotactile.input_evidence import TensorInput, decode_tensor_payload
from robotactile.kernel.contracts import ObservationRecord
from robotactile.observation_archive import read_observation_evidence

InputReference = Callable[[ObservationRecord], Mapping[str, np.ndarray]]


def read_tensor_input(row: dict) -> np.ndarray:
    """Decode retained numeric bytes, including explicit bfloat16, without Torch."""
    if not isinstance(row, dict) or set(row) != {f.name for f in fields(TensorInput)}:
        raise ValueError("complete tensor metadata and retained bytes required")
    shape = row["shape"]
    if (
        not isinstance(shape, list)
        or any(type(size) is not int or size < 0 for size in shape)
        or row["byte_order"] not in {"little", "big"}
        or not isinstance(row["device"], str)
        or not row["device"]
        or not isinstance(row["name"], str)
        or not row["name"]
    ):
        raise ValueError("invalid tensor metadata")
    supported = {
        f"torch.{np.dtype(t).name}": np.dtype(t)
        for t in (
            "bool",
            "int8",
            "int16",
            "int32",
            "int64",
            "uint8",
            "uint16",
            "uint32",
            "uint64",
            "float16",
            "float32",
            "float64",
            "complex64",
            "complex128",
        )
    }
    bf16 = row["dtype"] == "torch.bfloat16"
    dtype = np.dtype("uint16") if bf16 else supported.get(row["dtype"])
    if dtype is None:
        raise ValueError("unsupported recorded tensor dtype")
    tensor = TensorInput(**{**row, "shape": tuple(shape)})
    raw = decode_tensor_payload(tensor)
    if len(raw) != math.prod(shape) * dtype.itemsize:
        raise ValueError("tensor payload length differs from shape")
    actual = np.frombuffer(
        raw, dtype=dtype.newbyteorder("<" if tensor.byte_order == "little" else ">")
    ).reshape(shape)
    if bf16:
        # IEEE bfloat16 is exactly representable in float32. This is decoding,
        # not silently treating a recorded BF16 tensor as a float32 tensor.
        actual = (actual.astype(np.uint32) << 16).view(np.float32)
    if not np.isfinite(actual).all():
        raise ValueError("non-finite actual model input")
    return actual


def compare_tensor_input(
    row: dict, reference: np.ndarray, atol: float, *, reference_dtype: str | None = None
) -> float:
    """Compare dtype/shape and values; BF16 references use exact float32 values."""
    if (
        not isinstance(reference, np.ndarray)
        or reference.dtype.kind not in "biufc"
        or not np.isfinite(reference).all()
        or type(atol) not in (int, float)
        or not math.isfinite(atol)
        or atol < 0
    ):
        raise ValueError("input reference must return finite numeric arrays")
    expected_dtype = reference_dtype or f"torch.{reference.dtype.name}"
    if expected_dtype == "torch.bfloat16":
        if reference.dtype != np.float32 or np.any(reference.view(np.uint32) & 0xFFFF):
            raise ValueError("BF16 reference must contain exact BF16 float32 values")
    elif expected_dtype != f"torch.{reference.dtype.name}":
        raise ValueError("reference dtype does not describe its values")
    actual = read_tensor_input(row)
    if actual.shape != reference.shape or row["dtype"] != expected_dtype:
        raise ValueError("tensor shape, dtype or metadata differs from reference")
    if reference.dtype.kind in "biu":
        matches = np.array_equal(actual, reference)
        error = 0.0
    else:
        wider = np.complex128 if reference.dtype.kind == "c" else np.float64
        error = float(
            np.max(np.abs(actual.astype(wider) - reference.astype(wider)), initial=0)
        )
        matches = error <= atol
    if not matches:
        raise ValueError(
            f"actual input {row['name']!r} differs from independent reference"
        )
    return error


def read_forward_evidence(document: dict) -> list[list[dict]]:
    """Group ordered forward calls by their bound query, without choosing a phase."""
    episode, context = document["episode"], document["context"]
    evidence = episode.get("forward_input_evidence", {})
    if (
        evidence.get("schema") != "robotactile.forward-input-evidence.v1"
        or evidence.get("scope") != "selected_forward_arguments"
        or evidence.get("causal_use_verified") is not False
        or not isinstance(evidence.get("events"), list)
    ):
        raise ValueError("query-bound forward evidence required")
    groups: list[list[dict]] = [[] for _ in range(episode["query_count"])]
    previous_query = -1
    for event in evidence["events"]:
        query = event["query"]
        index = query["query_index"]
        if (
            type(index) is not int
            or not 0 <= index < len(groups)
            or index < previous_query
            or type(event["call_index"]) is not int
            or event["call_index"] != len(groups[index])
        ):
            raise ValueError("invalid forward query/call ordering")
        receipt = episode["inputs"][index]
        if (
            type(query["observation_index"]) is not int
            or query
            != {
                "episode_id": context["episode_id"],
                "query_index": index,
                "observation_index": receipt["observation_index"],
                "delivered_observation_sha256": receipt["delivered_observation_sha256"],
            }
            or not isinstance(event["module"], str)
            or not event["module"]
            or event["call_status"] not in {"entered", "completed", "failed"}
        ):
            raise ValueError("foreign forward query or invalid call status")
        groups[index].append(event)
        previous_query = index
    return groups


def validate_input_evidence(
    document: dict,
    *,
    module: str,
    expected_inputs: InputReference,
    atol: float = 0.0,
) -> dict:
    """Recompute every query's selected inputs from retained delivered observations.

    Module/reference/tolerance must come from trusted, versioned configuration,
    not worker claims. Dense NumPy-compatible Torch dtypes are compared without
    casting the recorded bytes; integer/bool comparisons are always exact.
    Resource cleanup is separately checked by the publication/scoring boundary.
    """
    if (
        not isinstance(module, str)
        or not module
        or not callable(expected_inputs)
        or type(atol) not in (int, float)
        or not math.isfinite(atol)
        or atol < 0
    ):
        raise ValueError(
            "explicit module, input reference and finite tolerance required"
        )
    validate_episode_receipt(
        document,
        require_clean=document.get("condition") == "Clean",
        require_cleanup=False,
    )
    streams = read_observation_evidence(document)
    episode = document["episode"]
    selected: set[int] = set()
    max_errors: dict[str, float] = {}
    tensor_count = 0
    for event in (
        event for group in read_forward_evidence(document) for event in group
    ):
        query = event["query"]
        index = query["query_index"]
        receipt = episode["inputs"][index]
        if event["module"] != module:
            continue
        if (
            index in selected
            or event["capture_error"] is not None
            or event["call_status"] != "completed"
        ):
            raise ValueError("exactly one successfully captured selected call required")
        references = expected_inputs(streams["delivered"][receipt["observation_index"]])
        if (
            not isinstance(references, Mapping)
            or not references
            or any(not isinstance(k, str) or not k for k in references)
        ):
            raise ValueError("input reference must return named tensors")
        rows = event["inputs"]
        if not isinstance(rows, list):
            raise ValueError("tensor evidence must be an ordered list")
        names = [row["name"] for row in rows]
        if len(names) != len(set(names)) or set(names) != set(references):
            raise ValueError("missing, duplicate or unexpected named input")
        for row in rows:
            name = row["name"]
            error = compare_tensor_input(row, references[name], atol)
            max_errors[name] = max(max_errors.get(name, 0.0), error)
            tensor_count += 1
        selected.add(index)
    if selected != set(range(episode["query_count"])):
        raise ValueError("selected forward evidence missing for one or more queries")
    return {
        "schema": "robotactile.input-validation.v1",
        "scope": "delivered_observation_to_selected_forward",
        "module": module,
        "matched_queries": len(selected),
        "matched_tensors": tensor_count,
        "atol": float(atol),
        "max_abs_error": max_errors,
        "fault_operator_validated": False,
        "causal_use_verified": False,
    }
