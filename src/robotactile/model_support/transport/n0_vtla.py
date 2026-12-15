"""N0-VTLA list/msgpack protocol over the shared synchronous ZMQ connection."""

from __future__ import annotations

from collections.abc import Mapping

import numpy as np

from robotactile.kernel.contracts import Array, freeze_array
from robotactile.model_support.transport._zmq import ZMQRequestReply


class N0VTLATransportError(RuntimeError):
    """The official server is unavailable or violates its wire contract."""


def _wire_value(value: object) -> object:
    if isinstance(value, np.ndarray):
        return value.tolist()
    if isinstance(value, Mapping):
        return {str(key): _wire_value(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_wire_value(item) for item in value]
    return value


class OfficialN0VTLAClient:
    """One synchronous connection; never resubmit a timed-out action."""

    def __init__(self, endpoint: str, *, timeout_ms: int = 120_000) -> None:
        try:
            self._connection = ZMQRequestReply(endpoint, timeout_ms=timeout_ms)
        except ImportError as error:
            raise N0VTLATransportError(str(error)) from error

    def _round_trip(self, request: Mapping[str, object]) -> Mapping[str, object]:
        if self._connection.closed:
            raise N0VTLATransportError("closed N0-VTLA client cannot send")
        try:
            response = self._connection.request(request, encode=_wire_value)
        except Exception as error:
            raise N0VTLATransportError("N0-VTLA ZMQ request failed") from error
        if not isinstance(response, Mapping):
            self.close()
            raise N0VTLATransportError("N0-VTLA response must be a mapping")
        if response.get("status") != "ok":
            message = response.get("message", "unknown server error")
            raise N0VTLATransportError(f"N0-VTLA server rejected request: {message}")
        return response

    def reset(self) -> None:
        self._round_trip({"cmd": "reset"})

    def infer(self, observation: Mapping[str, object]) -> Array:
        response = self._round_trip({"cmd": "predict", **dict(observation)})
        try:
            actions = np.asarray(response["actions"], dtype=np.float32)
        except (KeyError, TypeError, ValueError) as error:
            raise N0VTLATransportError(
                "N0-VTLA response actions are missing or invalid"
            ) from error
        if actions.ndim != 2 or not np.isfinite(actions).all():
            raise N0VTLATransportError("N0-VTLA actions must be a finite matrix")
        return freeze_array(actions, np.float32)

    def close(self) -> None:
        self._connection.close()
