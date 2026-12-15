"""Persistent, monitor-owned SSH transport for read-only JSON sampling."""

from __future__ import annotations

import json
import math
import os
import select
import shlex
import signal
import subprocess
import tempfile
import threading
import time
import uuid
from datetime import datetime, timezone
from typing import BinaryIO

from robotactile.fleet import _ssh_options


_MAX_REPLY = 1024 * 1024


def _monitor_options(argv: list[str], connect_timeout: float) -> list[str]:
    """Replace existing timeout options, including the generated jump command."""
    options = {
        "connecttimeout": f"ConnectTimeout={math.ceil(connect_timeout)}",
        "serveraliveinterval": "ServerAliveInterval=15",
        "serveralivecountmax": f"ServerAliveCountMax={max(3, math.ceil(connect_timeout / 15))}",
        "clearallforwardings": "ClearAllForwardings=yes",
    }
    result = argv[:1]
    index = 1
    while index < len(argv):
        value = argv[index]
        if value == "-o" and index + 1 < len(argv):
            option = argv[index + 1]
            key, _, setting = option.partition("=")
            if key.lower() in options:
                index += 2
                continue
            if key.lower() == "proxycommand" and setting not in {"none", "false"}:
                option = "ProxyCommand=" + shlex.join(
                    _monitor_options(shlex.split(setting), connect_timeout)
                )
            result.extend(["-o", option])
            index += 2
        else:
            result.append(value)
            index += 1
    # Prepend options before a possible ProxyCommand destination host. OpenSSH
    # uses the first value, so removing the originals above is intentional.
    return [result[0], *[item for option in options.values() for item in ("-o", option)],
            *result[1:]]


class MonitorChannel:
    """One thread owns one channel; failures close it before caller backoff."""

    def __init__(self, node: dict, program: str, *, connect_timeout: float,
                 stop: threading.Event, command: list[str] | None = None,
                 max_reply_bytes: int = _MAX_REPLY):
        if not math.isfinite(connect_timeout) or connect_timeout <= 0:
            raise ValueError("connect_timeout must be finite and positive")
        if type(max_reply_bytes) is not int or max_reply_bytes <= 0:
            raise ValueError("max_reply_bytes must be a positive integer")
        if command is not None and (not command or any(not isinstance(x, str) or not x for x in command)):
            raise ValueError("monitor command must be a nonempty argv list")
        self.node = node
        self.program = program
        self.connect_timeout = connect_timeout
        self.stop = stop
        self.command = command
        self.max_reply_bytes = max_reply_bytes
        self._process: subprocess.Popen | None = None
        self._stderr: BinaryIO | None = None
        self._buffer = bytearray()
        self._closing = False

    def _check_stop(self) -> None:
        if self.stop.is_set():
            raise ConnectionError("monitor stopped")

    def _wait(self, fd: int, deadline: float, phase: str, *, writing: bool = False) -> None:
        while True:
            self._check_stop()
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError(f"monitor {phase} timed out")
            readable, writable, _ = select.select(
                [] if writing else [fd], [fd] if writing else [], [], min(remaining, 0.5)
            )
            if readable or writable:
                return

    def _read(self, deadline: float, phase: str) -> dict:
        assert self._process is not None and self._process.stdout is not None
        fd = self._process.stdout.fileno()
        while True:
            self._check_stop()
            if time.monotonic() >= deadline:
                raise TimeoutError(f"monitor {phase} timed out")
            end = self._buffer.find(b"\n")
            if end >= 0:
                raw = bytes(self._buffer[:end])
                del self._buffer[:end + 1]
                row = json.loads(raw)
                if not isinstance(row, dict):
                    raise ConnectionError("monitor reply is not a JSON object")
                return row
            if len(self._buffer) >= self.max_reply_bytes:
                raise ConnectionError("monitor reply exceeds its configured size limit")
            self._wait(fd, deadline, phase)
            try:
                chunk = os.read(fd, min(65536, self.max_reply_bytes - len(self._buffer)))
            except BlockingIOError:
                continue
            if not chunk:
                raise ConnectionError("monitor SSH stdout closed")
            self._buffer.extend(chunk)

    def _connect(self) -> None:
        self._check_stop()
        deadline = time.monotonic() + self.connect_timeout
        command = self.command if self.command is not None else [
            *_ssh_options(self.node),
            self.node["ssh"]["host"],
            shlex.join([self.node["python"], "-u", "-B", "-c", self.program]),
        ]
        command = _monitor_options(command, self.connect_timeout)
        self._stderr = tempfile.TemporaryFile()
        self._process = subprocess.Popen(
            command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=self._stderr, start_new_session=True, bufsize=0,
        )
        assert self._process.stdin is not None and self._process.stdout is not None
        os.set_blocking(self._process.stdin.fileno(), False)
        os.set_blocking(self._process.stdout.fileno(), False)
        ready = self._read(deadline, "connection")
        if ready.get("type") != "ready" or ready.get("host") != self.node["plan"]["node_id"]:
            raise ConnectionError("monitor ready identity mismatch")

    def request(self, timeout: float) -> tuple[dict, str]:
        """Return the matching reply and local UTC request start, after ready."""
        if not math.isfinite(timeout) or timeout <= 0:
            raise ValueError("sample timeout must be finite and positive")
        try:
            if self._closing:
                self.close()
                if self._process is not None:
                    raise ConnectionError("previous monitor SSH child is still closing")
            if self._process is None:
                self._connect()
            self._check_stop()
            assert self._process is not None and self._process.stdin is not None
            nonce = uuid.uuid4().hex
            payload = (json.dumps({"request_id": nonce}) + "\n").encode()
            started_at = datetime.now(timezone.utc).isoformat()
            deadline = time.monotonic() + timeout
            fd = self._process.stdin.fileno()
            while payload:
                self._wait(fd, deadline, "sample", writing=True)
                try:
                    written = os.write(fd, payload)
                except BlockingIOError:
                    continue
                if written == 0:
                    raise ConnectionError("monitor SSH stdin closed")
                payload = payload[written:]
            row = self._read(deadline, "sample")
            if (row.get("request_id") != nonce
                    or row.get("host") != self.node["plan"]["node_id"]):
                raise ConnectionError("monitor sample request/host mismatch")
            return row, started_at
        except (OSError, ValueError) as exc:
            detail = ""
            if self._stderr is not None:
                self._stderr.seek(0, os.SEEK_END)
                self._stderr.seek(max(0, self._stderr.tell() - 2048))
                detail = self._stderr.read().decode(errors="replace").strip()
            self.close()
            error_type = TimeoutError if isinstance(exc, TimeoutError) else ConnectionError
            message = str(exc) if not detail else f"{exc}: {detail}"
            raise error_type(message) from exc

    def close(self) -> None:
        """Bounded cleanup; retain ownership until our SSH child is reaped."""
        process = self._process
        self._closing = True
        self._buffer.clear()
        if process is not None:
            if process.stdin is not None:
                try:
                    process.stdin.close()
                except OSError:
                    pass
            for sig in (signal.SIGTERM, signal.SIGKILL):
                try:
                    # No poll/wait before this first group signal: the owned,
                    # unreaped leader reserves the process-group identifier.
                    os.killpg(process.pid, sig)
                except PermissionError:
                    # Some macOS environments reject group signals. Let SSH's
                    # normal TERM cleanup close its proxy and remote command.
                    try:
                        process.send_signal(sig)
                    except OSError:
                        pass
                except OSError:
                    pass
                try:
                    process.wait(timeout=0.5)
                    break
                except subprocess.TimeoutExpired:
                    continue
                except OSError:
                    return
            else:
                # Do not drop the Popen or start a replacement over an unreaped
                # child. The next close/request can retry this same ownership.
                return
            if process.stdout is not None:
                try:
                    process.stdout.close()
                except OSError:
                    pass
            self._process = None
        if self._stderr is not None:
            try:
                self._stderr.close()
            except OSError:
                pass
            self._stderr = None
        self._closing = False
