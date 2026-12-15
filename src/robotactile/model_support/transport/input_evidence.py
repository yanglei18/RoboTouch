"""Opt-in request/response envelope for observations of remote model inputs.

Pair both endpoints around an existing synchronous transport/handler. Native
payloads and responses are opaque and unchanged, but the outer wire format is
new. No network stack, retries, model dispatch or scientific scoring lives here.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import asdict
from typing import TypeVar
from uuid import uuid4

from robotactile.input_evidence import (
    ForwardInput,
    QueryInputContext,
    TensorInput,
    current_query_context,
    decode_tensor_payload,
    merge_forward_inputs,
    query_input_scope,
)

SCHEMA = "robotactile.rpc-input-evidence.v1"
_T = TypeVar("_T")


def _object(value: object, keys: str, label: str) -> Mapping:
    if not isinstance(value, Mapping) or set(value) != set(keys.split()):
        raise ValueError(f"invalid {label} fields")
    return value


def _text(value: object, label: str) -> str:
    if not isinstance(value, str) or not value:
        raise ValueError(f"invalid {label}")
    return value


def _index(value: object, label: str) -> int:
    if type(value) is not int or value < 0:
        raise ValueError(f"invalid {label}")
    return value


def _hex(value: object, size: int, label: str) -> str:
    text = _text(value, label)
    if len(text) != size or any(c not in "0123456789abcdef" for c in text):
        raise ValueError(f"invalid {label}")
    return text


def _query(value: object) -> QueryInputContext | None:
    if value is None:
        return None
    row = _object(
        value,
        "episode_id query_index observation_index delivered_observation_sha256",
        "query",
    )
    return QueryInputContext(
        _text(row["episode_id"], "episode_id"),
        _index(row["query_index"], "query_index"),
        _index(row["observation_index"], "observation_index"),
        _hex(row["delivered_observation_sha256"], 64, "observation hash"),
    )


def _tensor(value: object) -> TensorInput:
    row = _object(
        value, "name shape dtype device sha256 byte_order payload_base64", "tensor"
    )
    if not isinstance(row["shape"], (list, tuple)):
        raise ValueError("invalid tensor shape")
    shape = tuple(_index(size, "tensor dimension") for size in row["shape"])
    if row["byte_order"] not in ("little", "big"):
        raise ValueError("invalid tensor byte order")
    payload = row["payload_base64"]
    if payload is not None and not isinstance(payload, str):
        raise ValueError("invalid tensor payload")
    tensor = TensorInput(
        _text(row["name"], "tensor name"),
        shape,
        _text(row["dtype"], "tensor dtype"),
        _text(row["device"], "tensor device"),
        _hex(row["sha256"], 64, "tensor hash"),
        row["byte_order"],
        payload,
    )
    if payload is not None:
        decode_tensor_payload(tensor)
    return tensor


def _events(value: object, query: QueryInputContext | None) -> tuple[ForwardInput, ...]:
    if not isinstance(value, list) or (query is None and value):
        raise ValueError("invalid forward events")
    events = []
    for index, item in enumerate(value):
        row = _object(
            item, "query call_index module inputs capture_error call_status", "event"
        )
        if _query(row["query"]) != query:
            raise ValueError("event query mismatch")
        if _index(row["call_index"], "call_index") != index:
            raise ValueError("event call indices must be continuous")
        if row["call_status"] not in ("completed", "failed"):
            raise ValueError("invalid event call status")
        error = row["capture_error"]
        if error is not None:
            _text(error, "capture_error")
        if not isinstance(row["inputs"], (list, tuple)):
            raise ValueError("invalid event inputs")
        inputs = tuple(_tensor(tensor) for tensor in row["inputs"])
        if len({tensor.name for tensor in inputs}) != len(inputs):
            raise ValueError("duplicate tensor names")
        if error is not None and inputs:
            raise ValueError("capture_error cannot carry captured inputs")
        assert query is not None  # nonempty events above require a query
        events.append(
            ForwardInput(
                query,
                index,
                _text(row["module"], "module"),
                inputs,
                error,
                row["call_status"],
            )
        )
    return tuple(events)


def call_with_input_evidence(
    payload: object, *, exchange: Callable[[dict[str, object]], object]
) -> object:
    """Call once, bind returned facts, then unwrap the original native response.

    A fresh nonce separates calls even within one query. Invalid/missing evidence
    envelopes raise ValueError: the stateful remote call may already have run,
    so callers must not retry it implicitly. A valid empty event list is allowed
    and means no observed forward inputs, not proof of exposure.
    """
    context = current_query_context()
    query = asdict(context) if context is not None else None
    nonce = uuid4().hex
    request = {
        "schema": SCHEMA,
        "request_nonce": nonce,
        "query": query,
        "payload": payload,
    }
    response = _object(
        exchange(request),
        "schema request_nonce query response events",
        "input evidence response",
    )
    if response["schema"] != SCHEMA or response["request_nonce"] != nonce:
        raise ValueError("input evidence schema or request nonce mismatch")
    if _query(response["query"]) != context:
        raise ValueError("input evidence response query mismatch")
    # Decode/check the entire batch before appending even the first event.
    events = _events(response["events"], context)
    if current_query_context() != context:
        raise ValueError("client query changed during exchange")
    merge_forward_inputs(events)
    return response["response"]


def serve_with_input_evidence(
    request: object, *, infer: Callable[[object], _T]
) -> dict[str, object]:
    """Bind context in the model-owning thread and call the native handler once.

    Install TorchInputCapture on the actual eager module separately. The payload
    itself is never used as forward evidence. Exceptions propagate through the
    original transport's failure path; this wrapper does not serialize/recreate
    arbitrary exceptions, fabricate actions, or claim a success response.
    """
    row = _object(
        request, "schema request_nonce query payload", "input evidence request"
    )
    if row["schema"] != SCHEMA:
        raise ValueError("input evidence request schema mismatch")
    nonce = _hex(row["request_nonce"], 32, "request nonce")
    query = _query(row["query"])
    with query_input_scope(query) as events:
        response = infer(row["payload"])
    return {
        "schema": SCHEMA,
        "request_nonce": nonce,
        "query": asdict(query) if query is not None else None,
        "response": response,
        "events": [asdict(event) for event in events],
    }
