"""Opt-in executor for Linux containers without systemd or writable cgroups.

A detached subreaper owns each task process tree. A private,
durable terminal record and an independent GPU probe are both needed to release
admission. Same-UID workers are trusted and can access same-UID control files;
this is not a security sandbox or a host/driver-reset service.
"""

from __future__ import annotations

import fcntl
import json
import math
import os
import signal
import socket
import stat
import subprocess
import sys
import time
import uuid
from contextlib import contextmanager
from dataclasses import asdict
from pathlib import Path
from typing import TYPE_CHECKING, Iterator

from robotactile._container_guardian import process_identity, write_json
from robotactile.execution_identity import ExecutionIdentity, User, resolve_identity
from robotactile.linux_executor import (
    RECOVERY_UNSUPPORTED,
    ExecutorUnavailable,
    GPUState,
    Limits,
    LinuxExecutor,
    Recipe,
    UnitState,
    _gpu_id,
    _memory_observation,
    _shared_health,
)
from robotactile.protocol import content_hash
from robotactile.results import ExecutionOwner

if TYPE_CHECKING:
    from robotactile.runtime import PythonRuntime


def _private_directory(path: Path, *, create: bool = True) -> None:
    if create:
        path.mkdir(parents=True, mode=0o700, exist_ok=True)
    info = path.lstat()
    if (
        not stat.S_ISDIR(info.st_mode)
        or info.st_uid != os.geteuid()
        or stat.S_IMODE(info.st_mode) & 0o077
    ):
        raise ExecutorUnavailable("executor state must be private and owned")


class ContainerExecutor:
    """Same lifecycle interface as LinuxExecutor, no implicit backend fallback.

    Requires Linux pidfds. Uses the current UID unless another user is explicit.
    All controller instances for this node must share state_dir. Restarting or
    losing the container/guardian is an unknown lifecycle, never an empty tree.
    """

    def __init__(
        self,
        limits: Limits,
        *,
        state_dir: Path,
        probe_python: str,
        probe_user: User = None,
        probe_runtime: PythonRuntime | None = None,
    ) -> None:
        from robotactile.runtime import PythonRuntime

        self.limits = limits
        self.root = Path(state_dir).absolute()
        _private_directory(self.root)
        self.probe_recipe = Recipe((probe_python,), "/", probe_user)
        self.probe_runtime = (
            probe_runtime
            if probe_runtime is not None
            else PythonRuntime(python=probe_python)
        )
        self._children: dict[str, subprocess.Popen] = {}

    @staticmethod
    def _environment_check() -> None:
        if sys.platform != "linux":
            raise ExecutorUnavailable("container backend requires Linux")
        if not hasattr(os, "pidfd_open") or not hasattr(signal, "pidfd_send_signal"):
            raise ExecutorUnavailable("Python pidfd APIs are required")
        # Verifies kernel support without signalling or changing any process.
        fd = os.pidfd_open(os.getpid())
        os.close(fd)

    def preflight(self) -> None:
        self._environment_check()
        LinuxExecutor._check_user(self.probe_recipe.user, "probe")
        self.boot_id()
        self.machine_id()

    @staticmethod
    def boot_id() -> str:
        return content_hash(
            [
                Path("/proc/sys/kernel/random/boot_id").read_text().strip(),
                os.readlink("/proc/self/ns/pid"),
            ]
        )

    @staticmethod
    def machine_id() -> str:
        # A copied /etc/machine-id need not distinguish containers. Deliberately
        # fence a replacement PID namespace instead of trusting its reused PIDs.
        return content_hash(
            [
                "container-subreaper-v1",
                socket.gethostname(),
                os.readlink("/proc/self/ns/pid"),
            ]
        )

    def _check_owner(self, owner: ExecutionOwner) -> None:
        self._environment_check()
        if not isinstance(owner, ExecutionOwner):
            raise ExecutorUnavailable("typed owner identity required")
        if owner.boot_id != self.boot_id() or owner.policy_sha256 != self.limits.sha256:
            raise ExecutorUnavailable("container boot/namespace or policy changed")
        _gpu_id(owner.gpu_uuid)

    def _directory(self, owner: ExecutionOwner) -> Path:
        return self.root / content_hash(owner.unit_name)

    @contextmanager
    def _lock(self, name: str) -> Iterator[None]:
        fd = os.open(
            self.root / (name + ".lock"), os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600
        )
        try:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                raise ExecutorUnavailable(
                    "container operation already in progress"
                ) from exc
            yield
        finally:
            os.close(fd)

    def _manifest(self, owner: ExecutionOwner) -> dict:
        self._check_owner(owner)
        root = self._directory(owner)
        try:
            _private_directory(root, create=False)
            manifest = json.loads((root / "manifest.json").read_text())
        except (OSError, ValueError) as exc:
            raise ExecutorUnavailable("execution manifest missing or invalid") from exc
        if (
            manifest.get("owner") != asdict(owner)
            or manifest.get("owner_sha256") != owner.sha256
            or manifest.get("machine_id") != self.machine_id()
        ):
            raise ExecutorUnavailable("execution owner/container identity mismatch")
        if "execution_identity" in manifest:
            try:
                recorded = ExecutionIdentity.from_dict(manifest["execution_identity"])
                if recorded != resolve_identity(manifest["recipe"].get("user")):
                    raise ValueError("execution identity changed")
            except (KeyError, TypeError, ValueError, PermissionError) as exc:
                raise ExecutorUnavailable("execution identity mismatch") from exc
        return manifest

    def inspect(self, owner: ExecutionOwner) -> UnitState:
        manifest = self._manifest(owner)
        process = self._children.get(owner.sha256)
        if process is not None and process.poll() is not None:
            del self._children[owner.sha256]
        try:
            status = json.loads((self._directory(owner) / "status.json").read_text())
        except (OSError, ValueError) as exc:
            raise ExecutorUnavailable(
                "guardian acknowledgement missing or invalid"
            ) from exc
        if (
            status.get("owner_sha256") != owner.sha256
            or status.get("invocation_id") != manifest["invocation_id"]
        ):
            raise ExecutorUnavailable("guardian invocation identity mismatch")
        terminal = (
            status.get("terminal") is True and status.get("children_reaped") is True
        )
        if terminal:
            if (
                type(status.get("exit_code")) is not int
                or status.get("stage") != "reaped"
            ):
                raise ExecutorUnavailable("incomplete guardian terminal evidence")
            if process is not None:
                try:
                    process.wait(timeout=min(self.limits.command_s, 1.0))
                except subprocess.TimeoutExpired:
                    pass  # Future operations reap only this executor's children.
                else:
                    self._children.pop(owner.sha256, None)
        else:
            try:
                _, starttime, state = process_identity(status["guardian_pid"])
            except (OSError, KeyError, TypeError) as exc:
                raise ExecutorUnavailable(
                    "guardian lost; descendants are unconfirmed"
                ) from exc
            if starttime != status.get("guardian_starttime") or state in {"Z", "X"}:
                raise ExecutorUnavailable(
                    "guardian lost/replaced; descendants are unconfirmed"
                )
        return UnitState(
            manifest["invocation_id"],
            not terminal,
            terminal,
            terminal,
            not terminal and status.get("stage") == "starting",
            status.get("exit_code"),
        )

    def start(
        self,
        owner: ExecutionOwner,
        recipe: Recipe,
        *,
        remaining_runtime_s: float | None = None,
    ) -> UnitState:
        for key, process in list(self._children.items()):
            if process.poll() is not None:
                del self._children[key]
        self.preflight()
        self._check_owner(owner)
        identity = LinuxExecutor._check_user(recipe.user, "worker")
        runtime_s = (
            self.limits.runtime_s
            if remaining_runtime_s is None
            else remaining_runtime_s
        )
        if (
            type(runtime_s) not in (float, int)
            or not math.isfinite(runtime_s)
            or not 0 < runtime_s <= self.limits.runtime_s
        ):
            raise ValueError(
                "remaining runtime must be positive and within original limit"
            )
        with self._lock(content_hash(owner.unit_name)):
            root = self._directory(owner)
            # mkdir is the durable no-relaunch reservation. A crash in any later
            # step leaves unknown evidence, not permission to execute again.
            try:
                root.mkdir(mode=0o700)
            except FileExistsError as exc:
                manifest = self._manifest(owner)
                if manifest.get("recipe") != {
                    **asdict(recipe),
                    "argv": list(recipe.argv),
                }:
                    raise ExecutorUnavailable("attempt recipe changed") from exc
                return self.inspect(owner)
            manifest = {
                "schema": "robotactile.container-execution.v1",
                "owner": asdict(owner),
                "owner_sha256": owner.sha256,
                "machine_id": self.machine_id(),
                "invocation_id": uuid.uuid4().hex,
                "recipe": asdict(recipe),
                "execution_identity": identity.to_dict(),
                "runtime_deadline": time.monotonic() + runtime_s,
                "close_grace_s": self.limits.close_grace_s,
                "stop_s": self.limits.stop_s,
            }
            write_json(root / "manifest.json", manifest)
            process = None
            launch_stage = "guardian_log"
            try:
                with (root / "guardian.log").open("xb") as log:
                    launch_stage = "guardian_spawn"
                    process = subprocess.Popen(
                        [
                            sys.executable,
                            "-c",
                            # SDK callers may load this checkout via sys.path only.
                            # Pin the guardian import without changing os.environ:
                            # its execve worker must inherit the original runtime.
                            "import runpy,sys; sys.path.insert(0,sys.argv.pop(1)); "
                            "runpy.run_module('robotactile._container_guardian',run_name='__main__')",
                            str(Path(__file__).resolve().parent.parent),
                            str(root),
                        ],
                        stdin=subprocess.DEVNULL,
                        stdout=log,
                        stderr=log,
                        start_new_session=True,
                        close_fds=True,
                    )
                    # Register before log.close(): once Popen has returned,
                    # even a later OSError is an unknown live lifecycle.
                    self._children[owner.sha256] = process
            except OSError as exc:
                if process is not None:
                    raise ExecutorUnavailable("guardian spawned; launch completion unknown") from exc
                # No Popen call occurred, or Popen synchronously failed and
                # reaped its failed-exec child. This is not an acknowledgement
                # timeout/crash and cannot have launched the guardian worker.
                write_json(root / "status.json", {
                    "owner_sha256": owner.sha256,
                    "invocation_id": manifest["invocation_id"],
                    "guardian_pid": None, "guardian_starttime": None,
                    "guardian_spawned": False,
                    "worker_spawned": False, "launch_phase": "preparing",
                    "terminal": True, "children_reaped": True,
                    "stage": "reaped", "exit_code": 70,
                    "failure": {"phase": "preparing", "stage": launch_stage,
                                "type": type(exc).__name__, "message": str(exc)},
                    "error": f"{type(exc).__name__}: {exc}",
                })
                return self.inspect(owner)
            deadline = time.monotonic() + self.limits.command_s
            while not (root / "status.json").exists():
                if process.poll() is not None or time.monotonic() >= deadline:
                    raise ExecutorUnavailable(
                        "guardian launch acknowledgement unavailable"
                    )
                time.sleep(0.02)
            return self.inspect(owner)

    def _request(self, owner: ExecutionOwner, name: str) -> None:
        state = self.inspect(owner)
        if state.stopped:
            return
        # Commands are monotonic, idempotent files in the owned state directory.
        # Same-UID execution trusts the worker rather than claiming isolation.
        # No signal is sent to an arbitrary PID, NVML host PID or external unit.
        with self._lock(content_hash(owner.unit_name)):
            target = self._directory(owner) / name
            if not target.exists():
                write_json(target, {"owner_sha256": owner.sha256})

    def request_close(self, owner: ExecutionOwner) -> None:
        self._request(owner, "close.request")

    def stop(self, owner: ExecutionOwner) -> None:
        self._request(owner, "stop.request")

    def retire_probes(self) -> list[dict]:
        """Archive only identity-verified, fully reaped probes of this policy.

        Call under the supervisor's exclusive policy gate before policy migration.
        Execution manifests/status remain in place; no process is signalled.
        """
        _private_directory(self.root, create=False)
        retired = []
        for pointer in sorted(self.root.glob("probe-*.json")):
            with self._lock(pointer.stem):
                fd = os.open(pointer, os.O_RDONLY | os.O_NOFOLLOW)
                with os.fdopen(fd, "rb") as stream:
                    info = os.fstat(stream.fileno())
                    if (
                        not stat.S_ISREG(info.st_mode)
                        or info.st_uid != os.geteuid()
                        or info.st_nlink != 1
                        or stat.S_IMODE(info.st_mode) & 0o022
                    ):
                        raise ExecutorUnavailable(
                            "probe pointer must be private and owned"
                        )
                    raw = stream.read(65_537)
                if len(raw) > 65_536:
                    raise ExecutorUnavailable("probe pointer exceeds limit")
                bound = ExecutionOwner.from_dict(json.loads(raw))
                self._check_owner(bound)
                if pointer.name != "probe-" + content_hash(bound.gpu_uuid) + ".json":
                    raise ExecutorUnavailable("probe pointer GPU identity mismatch")
                state = self.inspect(bound)
                if not state.stopped or not state.descendants_empty or state.pending:
                    raise ExecutorUnavailable(
                        "GPU probe is still unreaped; cannot retire"
                    )
                history = self.root / "probe-history"
                _private_directory(history)
                archive = history / (pointer.stem + "-" + uuid.uuid4().hex + ".json")
                # Hard-link first: a crash cannot lose the last durable pointer.
                os.link(pointer, archive, follow_symlinks=False)
                for directory in (history, self.root):
                    directory_fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
                    try:
                        os.fsync(directory_fd)
                    finally:
                        os.close(directory_fd)
                pointer.unlink()
                directory_fd = os.open(self.root, os.O_RDONLY | os.O_DIRECTORY)
                try:
                    os.fsync(directory_fd)
                finally:
                    os.close(directory_fd)
                retired.append({"owner_sha256": bound.sha256, "archive": str(archive)})
        return retired

    def probe(self, gpu_uuid: str) -> GPUState:
        _gpu_id(gpu_uuid)
        try:
            self.preflight()
            with self._lock("probe-" + content_hash(gpu_uuid)):
                active = self._probe_once(gpu_uuid, functional=True)
                if (
                    active.clients_absent is not True
                    or active.healthy is not True
                    or active.error
                ):
                    return active
                # A CUDA context must also disappear AFTER the functional probe
                # exits. A successful allocation is not proof of resource release.
                passive = self._probe_once(gpu_uuid, functional=False)
                if (
                    passive.clients_absent is not True
                    or passive.healthy is False
                    or passive.error not in ("", RECOVERY_UNSUPPORTED)
                    or (
                        passive.healthy is None
                        and passive.error != RECOVERY_UNSUPPORTED
                    )
                ):
                    return passive
                return GPUState(True, True, source="functional_exit_passive")
        except (ExecutorUnavailable, ValueError, TypeError, OSError, KeyError) as exc:
            return GPUState(None, None, f"{type(exc).__name__}: {exc}")

    def probe_shared(self, gpu_uuid: str) -> GPUState:
        """Bounded opt-in CUDA health check preserving actual GPU clients."""
        _gpu_id(gpu_uuid)
        try:
            self.preflight()
            with self._lock("probe-" + content_hash(gpu_uuid)):
                active = self._probe_once(gpu_uuid, functional=True, allow_busy=True)
                if active.healthy is not True or active.error:
                    return active
                passive = self._probe_once(gpu_uuid, functional=False)
                return _shared_health(
                    active, passive, "container_shared_functional_exit_passive"
                )
        except (ExecutorUnavailable, ValueError, TypeError, OSError, KeyError) as exc:
            return GPUState(None, None, f"{type(exc).__name__}: {exc}")

    def gpu_memory(self, gpu_uuid: str) -> dict[str, int]:
        """Read NVML memory in the bounded runtime; any unknown fails closed."""
        _gpu_id(gpu_uuid)
        try:
            self.preflight()
            with self._lock("probe-" + content_hash(gpu_uuid)):
                return _memory_observation(self._probe_command(
                    gpu_uuid, functional=False, command="memory"
                ))
        except (ExecutorUnavailable, ValueError, TypeError, OSError, KeyError) as exc:
            raise ExecutorUnavailable(f"GPU memory query failed: {exc}") from exc

    def _probe_once(
        self, gpu_uuid: str, *, functional: bool, allow_busy: bool = False
    ) -> GPUState:
        return GPUState(**self._probe_command(
            gpu_uuid, functional=functional, allow_busy=allow_busy
        ))

    def _probe_command(
        self, gpu_uuid: str, *, functional: bool,
        allow_busy: bool = False, command: str = "probe",
    ) -> dict:
        pointer = self.root / ("probe-" + content_hash(gpu_uuid) + ".json")
        if pointer.exists():
            previous = ExecutionOwner.from_dict(json.loads(pointer.read_text()))
            prior = self.inspect(previous)
            if not prior.stopped or not prior.descendants_empty or prior.pending:
                raise ExecutorUnavailable("previous GPU probe is still unreaped")
        nonce = uuid.uuid4().hex
        owner = ExecutionOwner(
            content_hash(nonce),
            "container-probe",
            self.boot_id(),
            gpu_uuid,
            1,
            f"probe-{nonce}",
            self.limits.sha256,
        )
        write_json(pointer, asdict(owner))
        recipe = self.probe_runtime.recipe(
            "robotactile.linux_executor",
            (command, gpu_uuid)
            + (("--functional",) if functional else ())
            + (("--allow-busy",) if allow_busy else ()),
            workspace=None,
            user=self.probe_recipe.user,
        )
        state = self.start(
            owner,
            recipe,
            remaining_runtime_s=min(self.limits.probe_s, self.limits.runtime_s),
        )
        deadline = (
            time.monotonic()
            + self.limits.probe_s
            + self.limits.close_grace_s
            + self.limits.stop_s
            + self.limits.command_s
        )
        while not state.stopped and time.monotonic() < deadline:
            time.sleep(0.05)
            state = self.inspect(owner)
        if (
            not state.stopped
            or not state.descendants_empty
            or state.pending
        ):
            raise ExecutorUnavailable("GPU probe lifecycle is not closed; state unknown")
        if state.exit_code != 0:
            # A failed but reaped infrastructure probe is not an unknown process
            # tree. Keep its evidence; the next ordinary probe call can retry it
            # under the same lock, without retrying any experiment attempt.
            status = json.loads((self._directory(owner) / "status.json").read_text())
            if (status.get("owner_sha256") != owner.sha256
                    or status.get("invocation_id") != state.invocation_id):
                raise ExecutorUnavailable("probe failure identity mismatch")
            failure = status.get("failure") or {}
            raise ExecutorUnavailable(
                f"GPU probe failed after verified reap: exit={state.exit_code}; "
                f"phase={failure.get('phase', 'worker')}; "
                f"error={failure.get('type', 'nonzero_exit')}"
            )
        with (self._directory(owner) / "worker.log").open("rb") as stream:
            raw = stream.read(1_048_577)
        if len(raw) > 1_048_576:
            raise ExecutorUnavailable("GPU probe response exceeds limit")
        doc = json.loads(raw)
        if doc.pop("gpu_uuid", None) != gpu_uuid:
            raise ValueError("probe returned another GPU")
        return doc
