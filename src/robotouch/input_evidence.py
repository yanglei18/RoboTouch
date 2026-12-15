"""Optional, query-bound observations of actual model forward arguments.

These facts do not prove causal use, correct preprocessing, or fault exposure.
They never promote the ordinary policy-boundary receipt or decide eligibility.
No ML framework is imported by the shared execution path.
"""

from __future__ import annotations

import base64
import hashlib
import json
import sys
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, replace
from typing import TypeVar


@dataclass(frozen=True)
class QueryInputContext:
    episode_id: str
    query_index: int
    observation_index: int
    delivered_observation_sha256: str


@dataclass(frozen=True)
class TensorInput:
    name: str
    shape: tuple[int, ...]
    dtype: str
    device: str
    sha256: str
    byte_order: str = sys.byteorder
    payload_base64: str | None = None


def tensor_payload_sha256(
    shape: tuple[int, ...], dtype: str, byte_order: str, payload: bytes
) -> str:
    """Portable identity for tensor logical bytes; no framework/NumPy required."""
    if (
        any(type(size) is not int or size < 0 for size in shape)
        or not isinstance(dtype, str)
        or not dtype
        or byte_order not in {"little", "big"}
    ):
        raise ValueError("invalid tensor metadata")
    header = json.dumps(
        {"byte_order": byte_order, "dtype": dtype, "shape": list(shape)},
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(header + b"\0" + payload).hexdigest()


def decode_tensor_payload(tensor: TensorInput) -> bytes:
    """Read optional retained bytes and check identity without loading a model.

    Missing raw data is an error, never reconstructed from a hash or fabricated.
    This verifies byte integrity, not the transformation from delivered pixels.
    """
    if tensor.payload_base64 is None:
        raise ValueError("tensor payload was not retained")
    payload = base64.b64decode(tensor.payload_base64, validate=True)
    if tensor_payload_sha256(
        tensor.shape, tensor.dtype, tensor.byte_order, payload
    ) != (tensor.sha256):
        raise ValueError("tensor payload hash mismatch")
    return payload


@dataclass(frozen=True)
class ForwardInput:
    query: QueryInputContext
    call_index: int
    module: str
    inputs: tuple[TensorInput, ...]
    capture_error: str | None
    call_status: str = "entered"


_ACTIVE: ContextVar[tuple[QueryInputContext, list[ForwardInput]] | None] = ContextVar(
    "robotactile_input_query", default=None
)
_T = TypeVar("_T")


@contextmanager
def query_input_scope(
    context: QueryInputContext | None,
) -> Iterator[list[ForwardInput]]:
    """A fresh event list per query; thread/task context is restored on failure.

    InferenceSession supplies this scope. A separate-process model service must
    explicitly bind its own request context; client-side context is not proof
    of remote execution. None explicitly suppresses an ambient query, for
    non-query RPC operations such as reset/commit.
    """
    events: list[ForwardInput] = []
    token = _ACTIVE.set((context, events) if context is not None else None)
    try:
        yield events
    finally:
        _ACTIVE.reset(token)


def current_query_context() -> QueryInputContext | None:
    """Read the immutable association without exposing the mutable recorder."""
    active = _ACTIVE.get()
    return active[0] if active is not None else None


def merge_forward_inputs(events: tuple[ForwardInput, ...]) -> None:
    """Append validated remote facts atomically, preserving local call order."""
    active = _ACTIVE.get()
    if active is None:
        if events:
            raise ValueError("forward evidence received outside a query")
        return
    context, recorded = active
    if any(event.query != context for event in events):
        raise ValueError("forward evidence query mismatch")
    offset = len(recorded)
    recorded.extend(
        replace(event, call_index=offset + index) for index, event in enumerate(events)
    )


def capture_forward_inputs(
    module: str,
    snapshot: Callable[[], tuple[TensorInput, ...]],
    forward: Callable[[], _T],
) -> _T:
    """Observe once, call once, preserve outputs and original model exceptions.

    Framework integrations call this at the actual forward entry, not at a
    client send boundary. Snapshot failures are visible missing evidence, not
    inference failures; snapshot is not even called outside a query scope.
    """
    active = _ACTIVE.get()
    if active is None:
        return forward()
    context, events = active
    index = len(events)
    # Reserve the index before snapshot/forward so nested observed modules have
    # distinct invocation identities within the same query.
    events.append(ForwardInput(context, index, module, (), None))
    try:
        tensors, error = snapshot(), None
    except Exception as exc:
        tensors, error = (), f"{type(exc).__name__}: {exc}"
    events[index] = replace(events[index], inputs=tensors, capture_error=error)
    try:
        result = forward()
    except BaseException:
        events[index] = replace(events[index], call_status="failed")
        raise
    events[index] = replace(events[index], call_status="completed")
    return result
