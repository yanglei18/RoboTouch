"""One concrete, opt-in systemd executor; importing it never touches a GPU.

This is a Linux reference backend, not a qualified deployment or a root shell
service. The caller supplies a trusted recipe. NVML is optional and is
queried in a separately bounded systemd service, never in the supervisor process.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import re
import signal
import subprocess
import sys
import tempfile
from contextlib import suppress
from dataclasses import asdict, dataclass
from pathlib import Path

from robotactile.execution_identity import (
    ExecutionIdentity,
    User,
    resolve_identity,
    validate_user,
)
from robotactile.protocol import content_hash
from robotactile.results import ExecutionOwner


class ExecutorUnavailable(RuntimeError):
    """An operation is unknown, not evidence of an empty or healthy device."""


@dataclass(frozen=True)
class Limits:
    runtime_s: float
    progress_s: float
    close_grace_s: float
    stop_s: float
    probe_s: float
    command_s: float

    def __post_init__(self) -> None:
        for value in asdict(self).values():
            if (
                type(value) not in (int, float)
                or not math.isfinite(value)
                or value <= 0
            ):
                raise ValueError(
                    "all infrastructure limits must be finite and positive"
                )

    @property
    def sha256(self) -> str:
        return content_hash(asdict(self))


@dataclass(frozen=True)
class Recipe:
    argv: tuple[str, ...]
    working_directory: str
    user: User = None

    def __post_init__(self) -> None:
        if (
            not isinstance(self.argv, tuple)
            or not self.argv
            or not all(isinstance(v, str) and v and "\0" not in v for v in self.argv)
            or not Path(self.argv[0]).is_absolute()
            or not isinstance(self.working_directory, str)
            or "\0" in self.working_directory
            or not Path(self.working_directory).is_absolute()
        ):
            raise ValueError("trusted absolute argv/cwd are required")
        validate_user(self.user)


@dataclass(frozen=True)
class UnitState:
    invocation_id: str
    active: bool
    stopped: bool
    descendants_empty: bool
    pending: bool
    exit_code: int | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.invocation_id, str) or not self.invocation_id:
            raise ValueError("unit invocation identity required")
        if any(
            type(v) is not bool
            for v in (
                self.active,
                self.stopped,
                self.descendants_empty,
                self.pending,
            )
        ):
            raise ValueError("unit facts require strict booleans")
        if self.exit_code is not None and type(self.exit_code) is not int:
            raise ValueError("exit code must be an integer or unknown")


@dataclass(frozen=True)
class GPUState:
    clients_absent: bool | None
    healthy: bool | None
    error: str = ""
    clients: tuple[dict, ...] = ()
    source: str = ""

    def __post_init__(self) -> None:
        if any(
            v is not None and type(v) is not bool
            for v in (self.clients_absent, self.healthy)
        ):
            raise ValueError("GPU facts must be booleans or unknown")
        if not isinstance(self.error, str):
            raise ValueError("probe error must be text")
        if not isinstance(self.source, str):
            raise ValueError("probe source must be text")
        clients = tuple(self.clients)
        for client in clients:
            if (
                not isinstance(client, dict)
                or type(client.get("pid")) is not int
                or client["pid"] <= 0
                or client.get("kind") not in {"compute", "graphics"}
            ):
                raise ValueError("GPU clients require positive host PIDs and kind")
        if clients and self.clients_absent is not False:
            raise ValueError("listed GPU clients cannot be absent or unknown")
        object.__setattr__(self, "clients", clients)

    @property
    def occupancy(self) -> str:
        return {True: "EMPTY", False: "BUSY", None: "UNKNOWN"}[self.clients_absent]

    @property
    def health(self) -> str:
        return {True: "HEALTHY", False: "UNHEALTHY", None: "UNKNOWN"}[self.healthy]

    @property
    def available(self) -> bool:
        return self.clients_absent is True and self.healthy is True and not self.error


def _gpu_id(value: str) -> str:
    if not isinstance(value, str) or not re.fullmatch(r"GPU-[A-Fa-f0-9-]{8,64}", value):
        raise ValueError("an explicit whole-device GPU UUID is required")
    return value


class LinuxExecutor:
    """Local system manager only. No SSH, sudo, shell=True or arbitrary signals.

    Uses the existing system manager and its permissions, without installing
    authorization rules. Current-UID execution assumes trusted worker code;
    selecting another non-root UID explicitly requires a root controller.
    """

    def __init__(
        self, limits: Limits, *, probe_python: str, probe_user: User = None
    ) -> None:
        self.limits = limits
        self.probe_recipe = Recipe((probe_python,), "/", probe_user)
        self._stuck: subprocess.Popen[bytes] | None = None
        self._stuck_kill_sent = False
        self._closed = False

    @staticmethod
    def _environment_check() -> None:
        """Cheap recovery gate: missing cgroup v2 files must never prove cleanup."""
        if sys.platform != "linux" or not Path("/run/systemd/system").is_dir():
            raise ExecutorUnavailable(
                "Linux with the system systemd manager is required"
            )
        if not Path("/sys/fs/cgroup/cgroup.controllers").is_file():
            raise ExecutorUnavailable("cgroup v2 is required")

    def preflight(self) -> None:
        self._environment_check()
        self._check_user(self.probe_recipe.user, "probe")
        self._run(["systemctl", "--version"])

    @staticmethod
    def _check_user(user: User, role: str) -> ExecutionIdentity:
        try:
            return resolve_identity(user)
        except (ValueError, PermissionError) as exc:
            raise ExecutorUnavailable(f"{role} identity: {exc}") from exc

    @staticmethod
    def boot_id() -> str:
        return Path("/proc/sys/kernel/random/boot_id").read_text().strip()

    @staticmethod
    def machine_id() -> str:
        identity = Path("/etc/machine-id").read_text().strip()
        if not re.fullmatch(r"[a-f0-9]{32}", identity) or identity == "0" * 32:
            raise ExecutorUnavailable("stable machine identity unavailable")
        return identity

    def _run(self, argv: list[str], *, timeout: float | None = None) -> str:
        # Do not use subprocess.run's unbounded post-timeout communicate(). A
        # stuck management command closes this executor instead of accumulating
        # probes. Temporary output files also avoid inherited-pipe EOF waits.
        if self._closed:
            raise ExecutorUnavailable("executor is closed")
        if self._stuck is not None and self._stuck.poll() is None:
            raise ExecutorUnavailable("previous management command is still unreaped")
        self._stuck = None
        self._stuck_kill_sent = False
        with tempfile.TemporaryFile() as out, tempfile.TemporaryFile() as err:
            process = subprocess.Popen(
                argv, stdout=out, stderr=err, start_new_session=True
            )
            try:
                process.wait(
                    timeout=self.limits.command_s if timeout is None else timeout
                )
            except subprocess.TimeoutExpired as exc:
                # Management clients may spawn helpers. Kill their local process
                # group, never an unverified execution unit or unrelated process.
                with suppress(ProcessLookupError):
                    os.killpg(process.pid, signal.SIGKILL)
                    self._stuck_kill_sent = True
                try:
                    process.wait(timeout=min(1.0, self.limits.command_s))
                except subprocess.TimeoutExpired:
                    self._stuck = process
                raise ExecutorUnavailable(
                    "management command timed out; state unknown"
                ) from exc
            if process.returncode:
                err.seek(0)
                raise ExecutorUnavailable(
                    err.read(4096).decode(errors="replace").strip()
                )
            out.seek(0)
            output = out.read(1_048_577)
            if len(output) > 1_048_576:
                raise ExecutorUnavailable("management response exceeds limit")
            return output.decode()

    def close(self) -> None:
        """Close the executor after bounded cleanup of its own stuck command.

        This is deliberately separate from execution-unit cleanup: systemd units
        and container guardians are owned by ``NodeSupervisor``.  The only
        process this method may signal is a management command started by this
        executor with ``start_new_session=True``.  If that child cannot be
        reaped within the configured bound, the lifecycle remains unknown and
        the executor stays unusable for further commands.
        """
        if self._closed:
            return
        process = self._stuck
        if process is None:
            self._closed = True
            return
        if process.poll() is None and not self._stuck_kill_sent:
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            else:
                self._stuck_kill_sent = True
        try:
            process.wait(timeout=self.limits.close_grace_s)
        except subprocess.TimeoutExpired as exc:
            raise ExecutorUnavailable(
                "management command remains unreaped; state unknown"
            ) from exc
        self._stuck = None
        self._stuck_kill_sent = False
        self._closed = True

    def _properties(self, unit: str) -> dict[str, str]:
        raw = self._run(
            [
                "systemctl",
                "show",
                unit,
                "--no-pager",
                "--property=LoadState,Description,InvocationID,ActiveState,SubState,ControlGroup,Job,MainPID,ExecMainPID,ExecMainCode,ExecMainStatus",
            ]
        )
        result = dict(line.split("=", 1) for line in raw.splitlines() if "=" in line)
        if result.get("LoadState") != "loaded":
            raise ExecutorUnavailable(
                "execution unit is missing; lifecycle is unconfirmed"
            )
        return result

    def _check_owner(self, owner: ExecutionOwner) -> None:
        self._environment_check()
        if not isinstance(owner, ExecutionOwner):
            raise ExecutorUnavailable("typed owner identity required")
        if not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.:@-]*\.service", owner.unit_name):
            raise ExecutorUnavailable("invalid service unit name")
        if self.boot_id() != owner.boot_id or self.limits.sha256 != owner.policy_sha256:
            raise ExecutorUnavailable("host boot or limits changed")
        _gpu_id(owner.gpu_uuid)

    def inspect(self, owner: ExecutionOwner) -> UnitState:
        self._check_owner(owner)
        values = self._properties(owner.unit_name)
        required = {
            "Description",
            "InvocationID",
            "ActiveState",
            "SubState",
            "ControlGroup",
            "Job",
            "MainPID",
            "ExecMainPID",
            "ExecMainCode",
            "ExecMainStatus",
        }
        if not required.issubset(values):
            raise ExecutorUnavailable("unit lifecycle properties are incomplete")
        if values.get("Description") != f"robotactile:{owner.sha256}":
            raise ExecutorUnavailable("unit identity does not match persisted owner")
        invocation = values.get("InvocationID", "")
        if not re.fullmatch(r"[a-fA-F0-9]{32}", invocation):
            raise ExecutorUnavailable("unit has no invocation identity")
        state = values.get("ActiveState")
        if state not in {"active", "activating", "deactivating", "inactive", "failed"}:
            raise ExecutorUnavailable("unrecognized unit state")
        # RemainAfterExit retains successful transient units, including their
        # invocation ID. Their processes can be stopped while the unit remains
        # active/exited. MainPID alone is insufficient during launch.
        exited = (
            state == "active"
            and values.get("SubState") == "exited"
            and values.get("MainPID") == "0"
            and values.get("ExecMainPID", "").isdigit()
            and int(values["ExecMainPID"]) > 0
            and values.get("ExecMainCode") in {"1", "2", "3"}
        )
        stopped = (
            state in {"inactive", "failed"} and values["MainPID"] == "0"
        ) or exited
        group = values.get("ControlGroup", "")
        empty = False
        if group:
            root = Path("/sys/fs/cgroup").resolve()
            path = (root / group.lstrip("/")).resolve()
            if not path.is_relative_to(root) or path == root:
                raise ExecutorUnavailable("invalid execution cgroup")
            try:
                events = dict(
                    line.split()
                    for line in (path / "cgroup.events").read_text().splitlines()
                )
                empty = events.get("populated") == "0"
            except FileNotFoundError:
                # The same known invocation is terminal and systemd removed its
                # cgroup. Missing unit/identity, unlike this case, is unknown.
                empty = stopped
        elif stopped:
            empty = True
        pending = values.get("Job") not in {"", "0", "0 /"}
        if exited:
            stopped = empty and not pending
        return UnitState(
            invocation,
            state in {"active", "activating"} and not stopped,
            stopped,
            empty,
            pending,
            int(values["ExecMainStatus"])
            if values.get("ExecMainStatus", "").isdigit()
            else None,
        )

    def start(
        self,
        owner: ExecutionOwner,
        recipe: Recipe,
        *,
        remaining_runtime_s: float | None = None,
    ) -> UnitState:
        runtime_s = (
            self.limits.runtime_s
            if remaining_runtime_s is None
            else remaining_runtime_s
        )
        if (
            type(runtime_s) not in (int, float)
            or not math.isfinite(runtime_s)
            or not 0 < runtime_s <= self.limits.runtime_s
        ):
            raise ValueError(
                "remaining runtime must be finite, positive, and within the original limit"
            )
        self._check_owner(owner)
        self._check_user(self.probe_recipe.user, "probe")
        identity = self._check_user(recipe.user, "worker")
        self.preflight()
        _gpu_id(owner.gpu_uuid)
        self._run(
            [
                "systemd-run",
                f"--unit={owner.unit_name}",
                f"--description=robotactile:{owner.sha256}",
                "--service-type=exec",
                "--property=Restart=no",
                "--property=KillMode=control-group",
                "--property=RemainAfterExit=yes",
                "--property=CollectMode=inactive",
                "--property=SendSIGKILL=yes",
                "--property=NoNewPrivileges=yes",
                "--property=ProtectControlGroups=yes",
                f"--property=RuntimeMaxSec={runtime_s}",
                f"--property=TimeoutStartSec={self.limits.command_s}",
                f"--property=TimeoutStopSec={self.limits.stop_s}",
                f"--uid={identity.uid}",
                f"--gid={identity.gid}",
                f"--working-directory={recipe.working_directory}",
                f"--setenv=CUDA_VISIBLE_DEVICES={owner.gpu_uuid}",
                f"--setenv=ROBOTACTILE_EXECUTION_OWNER={owner.sha256}",
                "--",
                *recipe.argv,
            ]
        )
        return self.inspect(owner)

    def request_close(self, owner: ExecutionOwner) -> None:
        state = self.inspect(
            owner
        )  # Never signal a unit selected only by an external name.
        if state.stopped and state.descendants_empty and not state.pending:
            return
        self._run(
            [
                "systemctl",
                "kill",
                "--kill-whom=main",
                "--signal=SIGTERM",
                owner.unit_name,
            ]
        )

    def stop(self, owner: ExecutionOwner) -> None:
        state = self.inspect(owner)
        if state.stopped and state.descendants_empty and not state.pending:
            return
        # An explicit stop can garbage-collect a transient unit before the next
        # inspection. Kill its verified process group instead: failures retain
        # metadata, and a prior normal exit remains active/exited. The controller
        # must still inspect pending jobs and cgroup.events after this request.
        self._run(
            [
                "systemctl",
                "kill",
                "--kill-whom=all",
                "--signal=SIGKILL",
                owner.unit_name,
            ]
        )

    def retire_probes(self) -> list[dict]:
        """No persistent probe pointers exist for the systemd backend."""
        return []

    def probe(self, gpu_uuid: str) -> GPUState:
        active = self._probe_once(gpu_uuid, functional=True)
        if not active.available:
            return active
        # systemd --wait completes only after the functional unit exits.
        passive = self._probe_once(gpu_uuid, functional=False)
        if passive.clients_absent is True and (
            passive.available
            or passive.healthy is None
            and passive.error == RECOVERY_UNSUPPORTED
        ):
            return GPUState(True, True, source="functional_exit_passive")
        return passive

    def probe_shared(self, gpu_uuid: str) -> GPUState:
        """Opt-in health observation; existing clients never imply availability."""
        active = self._probe_once(gpu_uuid, functional=True, allow_busy=True)
        if active.healthy is not True or active.error:
            return active
        passive = self._probe_once(gpu_uuid, functional=False)
        return _shared_health(active, passive, "systemd_shared_functional_exit_passive")

    def gpu_memory(self, gpu_uuid: str) -> dict[str, int]:
        return self._probe_command(gpu_uuid, functional=False, command="memory")

    def _probe_once(
        self, gpu_uuid: str, *, functional: bool, allow_busy: bool = False
    ) -> GPUState:
        try:
            return GPUState(**self._probe_command(
                gpu_uuid, functional=functional, allow_busy=allow_busy
            ))
        except (ExecutorUnavailable, ValueError, TypeError, OSError) as exc:
            return GPUState(None, None, str(exc))

    def _probe_command(
        self, gpu_uuid: str, *, functional: bool,
        allow_busy: bool = False, command: str = "probe",
    ) -> dict:
        _gpu_id(gpu_uuid)
        # One deterministic probe unit per UUID: a stuck probe cannot multiply.
        unit = f"robotactile-probe-{content_hash(gpu_uuid)[:24]}.service"
        try:
            self._environment_check()
            identity = self._check_user(self.probe_recipe.user, "probe")
            raw = self._run(
                [
                    "systemd-run",
                    "--quiet",
                    "--wait",
                    "--pipe",
                    "--collect",
                    f"--unit={unit}",
                    "--service-type=exec",
                    "--property=Restart=no",
                    "--property=KillMode=control-group",
                    "--property=SendSIGKILL=yes",
                    "--property=NoNewPrivileges=yes",
                    "--property=ProtectControlGroups=yes",
                    f"--property=RuntimeMaxSec={self.limits.probe_s}",
                    f"--property=TimeoutStopSec={self.limits.stop_s}",
                    f"--uid={identity.uid}",
                    f"--gid={identity.gid}",
                    "--",
                    self.probe_recipe.argv[0],
                    "-m",
                    "robotactile.linux_executor",
                    command,
                    gpu_uuid,
                    *(("--functional",) if functional else ()),
                    *(("--allow-busy",) if allow_busy else ()),
                ],
                timeout=self.limits.probe_s
                + self.limits.stop_s
                + self.limits.command_s,
            )
            doc = json.loads(raw)
            if doc.pop("gpu_uuid", None) != gpu_uuid:
                raise ValueError("probe returned another GPU")
            return _memory_observation(doc) if command == "memory" else doc
        except (ExecutorUnavailable, ValueError, TypeError, OSError) as exc:
            raise ExecutorUnavailable(str(exc)) from exc


RECOVERY_UNSUPPORTED = "GPU recovery action is unsupported by this driver"


def _shared_health(active: GPUState, passive: GPUState, source: str) -> GPUState:
    if (
        active.healthy is not True or active.error
        or passive.clients_absent is None
        or passive.healthy is False
        or passive.error not in ("", RECOVERY_UNSUPPORTED)
        or (passive.healthy is None and passive.error != RECOVERY_UNSUPPORTED)
    ):
        return passive
    return GPUState(
        passive.clients_absent, True, clients=passive.clients, source=source
    )


def _memory_observation(doc: dict) -> dict[str, int]:
    if set(doc) != {"total_bytes", "free_bytes", "used_bytes"}:
        raise ExecutorUnavailable("GPU memory response is unavailable")
    if any(type(value) is not int or value < 0 for value in doc.values()):
        raise ExecutorUnavailable("invalid GPU memory counters")
    if (doc["total_bytes"] <= 0 or doc["free_bytes"] > doc["total_bytes"]
            or doc["used_bytes"] > doc["total_bytes"]):
        raise ExecutorUnavailable("inconsistent GPU memory counters")
    return doc


def _nvml_memory(gpu_uuid: str) -> dict[str, int]:
    import pynvml

    _gpu_id(gpu_uuid)
    pynvml.nvmlInit()
    try:
        device = pynvml.nvmlDeviceGetHandleByUUID(gpu_uuid)
        actual = pynvml.nvmlDeviceGetUUID(device)
        if isinstance(actual, bytes):
            actual = actual.decode("ascii")
        if actual != gpu_uuid:
            raise ExecutorUnavailable("memory query returned another GPU")
        if pynvml.nvmlDeviceGetMigMode(device)[0] != 0:
            raise ExecutorUnavailable("MIG is outside this executor's support domain")
        info = pynvml.nvmlDeviceGetMemoryInfo(device)
        return _memory_observation({
            "total_bytes": info.total, "free_bytes": info.free, "used_bytes": info.used,
        })
    finally:
        pynvml.nvmlShutdown()


def _nvml_probe(
    gpu_uuid: str, *, functional: bool = False, allow_busy: bool = False
) -> GPUState:
    # Optional runtime dependency; absence/unsupported fields fail closed. This
    # read-only probe cannot certify future hardware reliability or real inference.
    import pynvml

    pynvml.nvmlInit()
    try:
        device = pynvml.nvmlDeviceGetHandleByUUID(gpu_uuid)
        if pynvml.nvmlDeviceGetMigMode(device)[0] != 0:
            return GPUState(None, None, "MIG is outside this executor's support domain")
        clients = tuple(
            {"pid": process.pid, "kind": kind, "namespace": "host_nvml"}
            for kind, processes in (
                ("compute", pynvml.nvmlDeviceGetComputeRunningProcesses(device)),
                ("graphics", pynvml.nvmlDeviceGetGraphicsRunningProcesses(device)),
            )
            for process in processes
        )

        def observation(healthy: bool | None, error: str = "") -> GPUState:
            return GPUState(not clients, healthy, error, clients, "nvml")

        if functional and clients and not allow_busy:
            return observation(None, "GPU has existing clients")
        field = pynvml.NVML_FI_DEV_GET_GPU_RECOVERY_ACTION
        value = pynvml.nvmlDeviceGetFieldValues(device, [field])[0]
        # R535 reports INVALID_ARGUMENT for the newer field 230, even with a
        # valid device handle. Only this exact per-field absence is compatible;
        # call failures, lost devices and other telemetry errors stay unknown.
        absent = value.nvmlReturn == getattr(
            pynvml, "NVML_ERROR_NOT_SUPPORTED", -1
        ) or (
            value.nvmlReturn == getattr(pynvml, "NVML_ERROR_INVALID_ARGUMENT", -2)
            and getattr(value, "fieldId", None) == field
        )
        if absent:
            if not functional:
                return observation(None, RECOVERY_UNSUPPORTED)
        elif value.nvmlReturn != pynvml.NVML_SUCCESS:
            return observation(None, "GPU recovery action is unavailable")
        else:
            fields = {
                getattr(pynvml, "NVML_VALUE_TYPE_UNSIGNED_INT", object()): "uiVal",
                getattr(pynvml, "NVML_VALUE_TYPE_UNSIGNED_LONG", object()): "ulVal",
                getattr(
                    pynvml, "NVML_VALUE_TYPE_UNSIGNED_LONG_LONG", object()
                ): "ullVal",
                getattr(pynvml, "NVML_VALUE_TYPE_SIGNED_LONG_LONG", object()): "sllVal",
            }
            field_name = fields.get(value.valueType)
            if field_name is None:
                return observation(None, "unsupported GPU recovery value type")
            recovery = getattr(value.value, field_name)
            if type(recovery) is not int:
                return observation(None, "invalid GPU recovery value")
            if recovery != 0:
                return observation(False)
        if functional:
            from robotactile._cuda_health import check

            check(gpu_uuid, pynvml.nvmlDeviceGetPciInfo(device).busId)
        return observation(True)
    finally:
        pynvml.nvmlShutdown()


def main() -> int:
    parser = argparse.ArgumentParser(description="Isolated GPU probe")
    parser.add_argument("command", choices=("probe", "memory"))
    parser.add_argument("gpu_uuid", type=_gpu_id)
    parser.add_argument(
        "--functional",
        action="store_true",
        help="Explicit bounded CUDA allocation/readback check",
    )
    parser.add_argument("--allow-busy", action="store_true")
    args = parser.parse_args()
    if args.allow_busy and (args.command != "probe" or not args.functional):
        parser.error("--allow-busy requires a functional health probe")
    if args.command == "memory":
        if args.functional:
            parser.error("memory query cannot be functional")
        try:
            doc = _nvml_memory(args.gpu_uuid)
        except Exception as exc:
            print(json.dumps({"gpu_uuid": args.gpu_uuid,
                              "error": f"{type(exc).__name__}: {exc}"}))
            return 1
        print(json.dumps({"gpu_uuid": args.gpu_uuid, **doc}))
        return 0
    try:
        state = _nvml_probe(
            args.gpu_uuid, functional=args.functional, allow_busy=args.allow_busy
        )
    except Exception as exc:
        state = GPUState(None, None, f"{type(exc).__name__}: {exc}")
    print(json.dumps({"gpu_uuid": args.gpu_uuid, **asdict(state)}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
