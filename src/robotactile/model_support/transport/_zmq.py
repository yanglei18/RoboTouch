"""Private synchronous REQ ownership, shared across model wire protocols.

No retries or model semantics. An uncertain exchange permanently closes this
connection; only the owning experiment controller may decide to run an attempt.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from importlib import import_module


class ZMQRequestReply:
    """Own one optional ZMQ context/socket, including failed construction."""

    def __init__(self, endpoint: str, *, timeout_ms: int = 120_000) -> None:
        if not isinstance(endpoint, str) or not endpoint.startswith("tcp://"):
            raise ValueError("endpoint must be a tcp:// address")
        if type(timeout_ms) is not int:
            raise TypeError("timeout_ms must be an integer")
        if timeout_ms < 1:
            raise ValueError("timeout_ms must be positive")
        try:
            zmq = import_module("zmq")
            self._msgpack = import_module("msgpack")
        except ImportError as error:
            raise ImportError(
                "install robotactile-next[zmq] (pyzmq, msgpack)"
            ) from error
        self.closed = True
        self._context = self._socket = None
        try:
            self._context = zmq.Context()
            self._socket = self._context.socket(zmq.REQ)
            self._socket.setsockopt(zmq.RCVTIMEO, timeout_ms)
            self._socket.setsockopt(zmq.SNDTIMEO, timeout_ms)
            self._socket.setsockopt(zmq.LINGER, 0)
            self._socket.connect(endpoint)
            self.closed = False
        except BaseException:
            self.close()
            raise

    def request(
        self,
        value: Mapping[str, object],
        *,
        encode: Callable[[object], object],
        decode: Callable[[object], object] = lambda value: value,
    ) -> object:
        if self.closed:
            raise RuntimeError("closed ZMQ connection cannot send")
        try:
            payload = self._msgpack.packb(encode(value), use_bin_type=True)
            self._socket.send(payload)
            reply = self._msgpack.unpackb(
                self._socket.recv(), raw=False, strict_map_key=False
            )
            return decode(reply)
        except BaseException:
            # REQ remains waiting after a recv timeout. Neither a retry nor a
            # reset on this socket can establish a fresh request/reply boundary.
            self.close()
            raise

    def close(self) -> None:
        self.closed = True
        try:
            if self._socket is not None:
                self._socket.close(linger=0)
                self._socket = None
        finally:
            if self._context is not None:
                self._context.term()
                self._context = None
