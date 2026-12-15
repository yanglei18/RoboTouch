"""Small, explicit Python environments shared by single and batch workers.

This module never installs packages, changes system permissions or imports model
dependencies. Runtime configuration contains placement, not scientific settings.
"""

from __future__ import annotations

import errno
import math
import os
import re
import secrets
import socket
import subprocess
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Mapping

from robotactile.artifacts import read_json, write_json
from robotactile.endpoint import (
    EndpointConflict,
    EndpointReservation,
    listener_owned,
    process_tree,
)
from robotactile.execution_identity import prepare_workspace
from robotactile.linux_executor import Recipe
from robotactile.protocol import content_hash, require_sha256
from robotactile.resources import ResourceScope
from robotactile.results import Failure, FailureKind, RuntimeFailure

_OWNER_KEYS = {"CUDA_VISIBLE_DEVICES", "ROBOTACTILE_EXECUTION_OWNER"}
_PYTHON_KEYS = {"PYTHONPATH", "PYTHONHOME"}
_CLEAR = ("PYTHONHOME", "PYTHONPATH", "LD_PRELOAD")
_CACHE_KEYS = {
    "XDG_CACHE_HOME",
    "TMPDIR",
    "PYTHONPYCACHEPREFIX",
    "TORCH_EXTENSIONS_DIR",
}


class LocalService:
    """A worker-owned subprocess, never detached from the outer guardian.

    Close is cooperative and bounded. Only NodeSupervisor can establish that
    descendants and GPU clients are gone; this class never resets a GPU or
    claims that a listening socket means model/scientific readiness.
    """

    def __init__(
        self, command: list[str], env: dict[str, str], cwd: str, log: Path
    ) -> None:
        self.stream = log.open("xb", buffering=0)
        self._closed = False
        try:
            self.process = subprocess.Popen(
                command,
                cwd=cwd,
                env=env,
                stdout=self.stream,
                stderr=subprocess.STDOUT,
                start_new_session=True,
            )
        except BaseException:
            self.stream.close()
            raise

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        try:
            if self.process.poll() is None:
                self.process.terminate()
            self.process.wait(timeout=10)
        finally:
            self.stream.close()


def _probe_local_endpoint(endpoint: tuple[str, int], timeout: float) -> None:
    """Connect from a distinct local port; never create a TCP self-connection.

    The destination may be inside the OS ephemeral range. An unbound connect
    can select that very port on Linux and report success without a listener.
    Choose a non-target high source port before binding: even briefly binding
    the destination during startup could make the child fail with EADDRINUSE.
    OS entropy leaves model RNG state untouched. Never enable socket reuse.
    """
    for _ in range(32):
        source_port = 32768 + secrets.randbelow(32768)
        if source_port == endpoint[1]:
            continue
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
            try:
                probe.bind((endpoint[0], source_port))
            except OSError as exc:
                if exc.errno == errno.EADDRINUSE:
                    continue
                raise
            probe.settimeout(timeout)
            probe.connect(endpoint)
            return
    raise OSError(errno.EADDRINUSE, "no distinct local probe source port available")


def start_local_service(
    scope: ResourceScope,
    *,
    command: list[str],
    environment: dict[str, str],
    cwd: str,
    log: Path,
    port: int,
    startup_s: float,
    attempt_id: str | None = None,
    command_factory: Callable[[int], list[str]] | None = None,
    expected_metadata: Mapping[str, object] | None = None,
    metadata_probe: Callable[[tuple[str, int], float], Mapping[str, object]]
    | None = None,
) -> LocalService:
    """Start through one bounded, owned-listener manager, including legacy calls.

    Legacy callers retain their explicit fixed port and client handshake; no
    endpoint is silently rewritten. Dynamic placement requires an attempt ID
    and command_factory. TCP availability is never model/scientific readiness.
    Failed startup leaves the child owned by scope for guardian cleanup.
    """
    if (
        type(port) is not int
        or not (0 if attempt_id is not None else 1) <= port <= 65535
    ):
        raise ValueError("service port must be an integer in the supported range")
    if (
        isinstance(startup_s, bool)
        or not isinstance(startup_s, (int, float))
        or not math.isfinite(startup_s)
        or startup_s <= 0
    ):
        raise ValueError("service startup_s must be finite and positive")
    if (
        not isinstance(command, list)
        or not command
        or not command[0]
        or any(not isinstance(arg, str) or "\0" in arg for arg in command)
    ):
        raise ValueError("service command requires shell-free string arguments")
    if attempt_id is not None:
        if (
            not isinstance(attempt_id, str)
            or not attempt_id.strip()
            or "\0" in attempt_id
        ):
            raise ValueError("service attempt_id must be non-empty text")
        if command_factory is None and port == 0:
            raise ValueError("dynamic endpoint requires command_factory")
    elif (
        command_factory is not None
        or expected_metadata is not None
        or metadata_probe is not None
    ):
        raise ValueError("service placement/identity options require attempt_id")
    metadata = dict(expected_metadata or {})
    content_hash(metadata)
    try:
        return _start_attempt_service(
            scope,
            command=command,
            command_factory=command_factory,
            environment=environment,
            cwd=cwd,
            log=log,
            port=port,
            startup_s=startup_s,
            attempt_id=attempt_id or str(log.absolute()),
            expected_metadata=metadata,
            metadata_probe=metadata_probe,
        )
    except EndpointConflict as exc:
        raise RuntimeFailure(
            Failure(
                "model_service_bind_conflict",
                FailureKind.TRANSIENT,
                str(exc),
                (
                    f"log={getattr(exc, 'service_log', log).absolute()}",
                    f"endpoint={getattr(exc, 'endpoint', ('127.0.0.1', port))}",
                ),
            )
        ) from exc
    except TimeoutError as exc:
        raise RuntimeFailure(
            Failure(
                "model_service_startup_timeout",
                FailureKind.TRANSIENT,
                str(exc),
                (
                    f"log={getattr(exc, 'service_log', log).absolute()}",
                    f"endpoint={getattr(exc, 'endpoint', ('127.0.0.1', port))}",
                ),
            )
        ) from exc


def _service_exited(status: int, log: Path, endpoint: tuple[str, int]) -> None:
    """Classify only explicit bind errno in a bounded tail of this launch log."""
    try:
        with log.open("rb") as stream:
            stream.seek(0, os.SEEK_END)
            stream.seek(max(0, stream.tell() - 65536))
            tail = stream.read(65536)
    except OSError:
        tail = b""
    message = f"model server exited: {status}; see {log.name}"
    if re.search(
        rb"\bEADDRINUSE\b|\[Errno (?:48|98|10048)\]",
        tail,
        re.IGNORECASE,
    ):
        raise EndpointConflict(f"{message}; endpoint={endpoint}; EADDRINUSE")
    raise RuntimeFailure(
        Failure(
            "model_service_exited",
            FailureKind.DETERMINISTIC,
            message,
            (f"log={log.absolute()}", f"endpoint={endpoint}", f"exit_status={status}"),
        )
    )


def _start_attempt_service(
    scope: ResourceScope,
    *,
    command: list[str],
    command_factory: Callable[[int], list[str]] | None,
    environment: dict[str, str],
    cwd: str,
    log: Path,
    port: int,
    startup_s: float,
    attempt_id: str,
    expected_metadata: dict[str, object],
    metadata_probe: Callable[[tuple[str, int], float], Mapping[str, object]] | None,
) -> LocalService:
    """One startup budget, at most two bind recoveries, and no foreign adoption.

    OS listener ancestry proves local ownership. A supplied protocol metadata
    probe adds the original model handshake; absent probes are recorded as
    unverified metadata, never converted into a scientific readiness verdict.
    """
    deadline = time.monotonic() + startup_s
    for index in range(3):
        if time.monotonic() >= deadline:
            raise TimeoutError("model server startup deadline")
        if port:
            try:
                _probe_local_endpoint(("127.0.0.1", port), min(1, startup_s))
            except ConnectionRefusedError:
                pass
            else:
                raise EndpointConflict("model service endpoint already listening")
        try:
            reservation = scope.own(EndpointReservation(port))
        except OSError as exc:
            if exc.errno != errno.EADDRINUSE:
                raise
            if port or index == 2:
                raise EndpointConflict(str(exc)) from exc
            continue
        endpoint = ("127.0.0.1", reservation.port)
        selected = command_factory(reservation.port) if command_factory else command
        if (
            not isinstance(selected, list)
            or not selected
            or any(not isinstance(arg, str) or "\0" in arg for arg in selected)
        ):
            raise ValueError("service command requires shell-free string arguments")
        attempt_log = (
            log if index == 0 else log.with_name(f"{log.stem}.bind-{index}{log.suffix}")
        )
        receipt = attempt_log.with_name(attempt_log.name + ".service.json")
        identity = {
            "attempt_id": attempt_id,
            "startup_index": index,
            "endpoint": list(endpoint),
            "command_sha256": content_hash(selected),
            "expected_metadata": expected_metadata,
        }
        reservation.handoff()
        server = scope.own(LocalService(selected, environment, cwd, attempt_log))
        server.endpoint = endpoint
        server.service_identity = {**identity, "pid": server.process.pid}
        seen: set[int] = {server.process.pid}
        write_json(
            receipt,
            {
                **server.service_identity,
                "status": "starting",
                "metadata_verified": False,
            },
        )
        try:
            while True:
                seen.update(process_tree(server.process.pid, include_group=True))
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError("model server startup deadline")
                status = server.process.poll()
                try:
                    _probe_local_endpoint(endpoint, min(1, remaining))
                except (ConnectionRefusedError, TimeoutError):
                    if status is not None:
                        _service_exited(status, attempt_log, endpoint)
                    time.sleep(min(0.1, remaining))
                    continue
                if not listener_owned(endpoint[1], seen):
                    raise EndpointConflict(
                        "actual listener does not belong to this attempt service"
                    )
                if status is not None or server.process.poll() is not None:
                    _service_exited(server.process.returncode, attempt_log, endpoint)
                observed = (
                    dict(metadata_probe(endpoint, remaining))
                    if metadata_probe
                    else None
                )
                if observed is not None and observed != expected_metadata:
                    raise ValueError("model service metadata identity mismatch")
                if time.monotonic() >= deadline:
                    raise TimeoutError("model server startup deadline")
                write_json(
                    receipt,
                    {
                        **server.service_identity,
                        "status": "listening",
                        "listener_owned": True,
                        "observed_process_tree": sorted(seen),
                        "observed_metadata": observed,
                        "metadata_verified": observed is not None,
                    },
                    replace=True,
                )
                return server
        except EndpointConflict as exc:
            exc.service_log = attempt_log
            exc.endpoint = endpoint
            write_json(
                receipt,
                {
                    **server.service_identity,
                    "status": "bind_conflict",
                    "errno": errno.EADDRINUSE,
                    "metadata_verified": False,
                },
                replace=True,
            )
            if command_factory is None or index == 2:
                raise
            server.close()
            if process_tree(server.process.pid, include_group=True):
                raise RuntimeError(
                    "service process group remains; external cleanup required"
                ) from None
            # Never relaunch beside surviving torchrun descendants. W1 owns
            # process-tree cleanup; this is only a read-only recovery gate.
            for pid in seen - {server.process.pid}:
                try:
                    os.kill(pid, 0)
                except ProcessLookupError:
                    continue
                raise RuntimeError(
                    "service descendants remain; external cleanup required"
                ) from None
            reservation.close()
            port = 0
        except BaseException as exc:
            if isinstance(exc, TimeoutError):
                exc.service_log = attempt_log
                exc.endpoint = endpoint
            write_json(
                receipt,
                {
                    **server.service_identity,
                    "status": "startup_failed",
                    "error_type": type(exc).__name__,
                    "metadata_verified": False,
                },
                replace=True,
            )
            raise
    raise AssertionError("bounded startup attempts exhausted")


def _overrides(values: Mapping[str, str | None]) -> dict[str, str | None]:
    if not isinstance(values, Mapping) or any(
        not isinstance(key, str)
        or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", key)
        or key in _OWNER_KEYS | _PYTHON_KEYS | _CACHE_KEYS
        or (value is not None and (not isinstance(value, str) or "\0" in value))
        for key, value in values.items()
    ):
        raise ValueError(
            "environment requires non-reserved names and string/null values"
        )
    return dict(values)


def _pythonpath(paths: tuple[str, ...]) -> str:
    if not isinstance(paths, tuple) or any(
        not isinstance(path, str)
        or not Path(path).is_absolute()
        or "\0" in path
        or os.pathsep in path
        for path in paths
    ):
        raise ValueError("pythonpath requires absolute paths without path separators")
    return os.pathsep.join(paths)


def isolated_environment(
    inherited: Mapping[str, str],
    *,
    pythonpath: tuple[str, ...],
    environment: Mapping[str, str | None] | None = None,
) -> dict[str, str]:
    """Separate Python runtimes without discarding GPU ownership or native paths.

    LD_LIBRARY_PATH is retained because an existing launcher may need it. A
    deployment can explicitly unset it via environment={"LD_LIBRARY_PATH": None}.
    HOME is preserved: model caches must not be silently moved and redownloaded.
    """
    result = {key: value for key, value in inherited.items() if key not in _CLEAR}
    result["PYTHONPATH"] = _pythonpath(pythonpath)
    for key, value in _overrides({} if environment is None else environment).items():
        if value is None:
            result.pop(key, None)
        else:
            result[key] = value
    return result


@dataclass(frozen=True)
class PythonRuntime:
    python: str = sys.executable
    pythonpath: tuple[str, ...] = ()
    environment: dict[str, str | None] = field(default_factory=dict)
    working_directory: str | None = None

    def __post_init__(self) -> None:
        for name, value in (
            ("python", self.python),
            ("working_directory", self.working_directory),
        ):
            if value is None and name == "working_directory":
                continue
            if (
                not isinstance(value, str)
                or "\0" in value
                or not Path(value).is_absolute()
            ):
                raise ValueError(f"{name} must be an absolute path")
        _pythonpath(self.pythonpath)
        object.__setattr__(self, "environment", _overrides(self.environment))

    @classmethod
    def from_dict(cls, document: dict) -> PythonRuntime:
        if not isinstance(document, dict) or document.keys() - {
            "python",
            "pythonpath",
            "environment",
            "working_directory",
        }:
            raise ValueError(
                "runtime accepts only python/pythonpath/environment/working_directory"
            )
        paths = document.get("pythonpath", [])
        if not isinstance(paths, list):
            raise ValueError("runtime pythonpath must be a list")
        return cls(**{**document, "pythonpath": tuple(paths)})

    def to_dict(self) -> dict:
        return dict(
            python=self.python,
            pythonpath=list(self.pythonpath),
            environment=dict(self.environment),
            working_directory=self.working_directory,
        )

    def recipe(
        self,
        module: str,
        arguments: tuple[str, ...],
        *,
        workspace: Path | None,
        user: str | int | None = None,
        scratch: Path | None = None,
    ) -> Recipe:
        """Build one shell-free launch recipe; provision only task-owned folders."""
        if workspace is not None:
            workspace = Path(workspace).absolute()
            prepare_workspace(workspace, user)
            scratch = workspace if scratch is None else Path(scratch).absolute()
            prepare_workspace(scratch, user)
            for name in ("cache", "tmp"):
                prepare_workspace(scratch / name, user)
        elif scratch is not None:
            raise ValueError("scratch requires a worker workspace")
        # Explicit runtime paths select the frozen worker package. The control
        # package is only a fallback, so upgrading it cannot shadow that source.
        paths = (*self.pythonpath, str(Path(__file__).resolve().parents[1]))
        values = isolated_environment(
            {}, pythonpath=paths, environment=self.environment
        )
        if scratch is not None:
            values.update(
                XDG_CACHE_HOME=str(scratch / "cache"),
                TMPDIR=str(scratch / "tmp"),
                PYTHONPYCACHEPREFIX=str(scratch / "cache" / "pycache"),
                TORCH_EXTENSIONS_DIR=str(scratch / "cache" / "torch_extensions"),
            )
        removed = sorted(
            set(_CLEAR)
            | {key for key, value in self.environment.items() if value is None}
        )
        return Recipe(
            (
                "/usr/bin/env",
                *(arg for key in removed for arg in ("-u", key)),
                *(f"{key}={value}" for key, value in sorted(values.items())),
                self.python,
                "-m",
                module,
                *arguments,
            ),
            self.working_directory
            or (str(workspace) if workspace is not None else "/"),
            user,
        )


def load_runtimes(
    path: Path, *, expected_sha256: str | None = None
) -> dict[str, PythonRuntime]:
    """Load optional worker/probe overrides; all paths are explicit node paths."""
    document = read_json(path)
    if expected_sha256 is not None:
        require_sha256(expected_sha256)
        if content_hash(document) != expected_sha256:
            raise ValueError("runtime profile differs from the dispatched identity")
    if (
        not isinstance(document, dict)
        or document.get("schema") != "robotactile.runtime.v1"
        or document.keys()
        - {
            "schema",
            "worker",
            "probe",
        }
    ):
        raise ValueError(
            "expected robotactile.runtime.v1 with worker/probe profiles only"
        )
    return {
        role: PythonRuntime.from_dict(document[role])
        for role in ("worker", "probe")
        if role in document
    }
