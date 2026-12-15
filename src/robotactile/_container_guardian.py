"""Private Linux child-subreaper, deliberately independent of the controller.

Only the trusted controller starts this process. It never imports a model/CUDA.
ECHILD after reaping, not an empty PID snapshot, is the terminal lifecycle proof.
The boundary covers ordinary fork/exec/setsid descendants, not malicious workers
or jobs delegated to an external service. Same-UID workers can modify control
files; evidence assumes trusted research code. Lost guardian evidence fails closed.
"""

from __future__ import annotations

import ctypes
import json
import os
import re
import signal
import stat
import subprocess
import sys
import time
import xml.etree.ElementTree as ET
from collections.abc import Callable
from contextlib import suppress
from pathlib import Path

from robotactile.artifacts import (
    _json_regular,
    _json_unchanged,
    _unique,
    read_json,
)
from robotactile.artifacts import (
    write_json as write_private_json,
)
from robotactile.execution_identity import ExecutionIdentity, resolve_identity
from robotactile.protocol import content_hash
from robotactile.results import ExecutionBinding, ExecutionOwner


def _owned_infrastructure_probe(manifest: dict) -> bool:
    """Recognize only the executor's bounded health/memory probe recipes."""
    if manifest["owner"].get("node_id") != "container-probe":
        return False
    owner = ExecutionOwner.from_dict(manifest["owner"])
    nonce = owner.unit_name.removeprefix("probe-")
    argv = manifest["recipe"]["argv"]
    if (
        owner.sha256 != manifest["owner_sha256"]
        or owner.generation != 1
        or not re.fullmatch(r"probe-[0-9a-f]{32}", owner.unit_name)
        or owner.binding_sha256 != content_hash(nonce)
        or not re.fullmatch(r"GPU-[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}", owner.gpu_uuid)
        or manifest["recipe"]["working_directory"] != "/"
        or not isinstance(argv, list)
        or not all(isinstance(arg, str) and "\0" not in arg for arg in argv)
        or argv.count("-m") != 1
        or argv[0] != "/usr/bin/env"
    ):
        raise ValueError("invalid container infrastructure probe identity/recipe")
    module_index = argv.index("-m")
    tail = ["-m", "robotactile.linux_executor", "probe", owner.gpu_uuid]
    allowed = (
        tail, [*tail, "--functional"],
        [*tail, "--functional", "--allow-busy"],
        ["-m", "robotactile.linux_executor", "memory", owner.gpu_uuid],
    )
    if module_index < 2 or argv[module_index:] not in allowed:
        raise ValueError("container infrastructure probe command differs")
    if not Path(argv[module_index - 1]).is_absolute():
        raise ValueError("container infrastructure probe Python must be absolute")
    prefix = iter(argv[1:module_index - 1])
    removed, assigned = set(), []
    for argument in prefix:
        if argument == "-u":
            name = next(prefix, "")
            if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", name):
                raise ValueError("invalid infrastructure probe environment removal")
            removed.add(name)
        elif re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*=.*", argument, re.DOTALL):
            assigned.append(argument.partition("=")[0])
        else:
            raise ValueError("invalid infrastructure probe environment prefix")
    if not {"PYTHONHOME", "PYTHONPATH", "LD_PRELOAD"} <= removed or assigned.count("PYTHONPATH") != 1:
        raise ValueError("container infrastructure probe lacks original runtime prefix")
    return True


def _graphics_environment(root: Path, manifest: dict, identity: ExecutionIdentity) -> dict[str, str]:
    """Optional node/campaign infrastructure; never rewrite the scientific recipe.

    A private HOME is only a finite compatibility view of existing home entries.
    It is not a mount namespace and does not promise arbitrary HOME equivalence.
    """
    # Health probes share this executor directory but never launch a renderer or
    # worker request. Do not let a worker-only opt-in block cleanup/release.
    if _owned_infrastructure_probe(manifest):
        return {}
    config_path = root.parent / "graphics-profile.json"
    try:
        fd = os.open(config_path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return {}
    with os.fdopen(fd, "rb") as stream:
        before = _json_regular(stream.fileno())
        if before.st_uid != os.geteuid() or before.st_mode & 0o077 or before.st_size > 65536:
            raise ValueError("graphics opt-in must be an owned private bounded file")
        raw = stream.read(65537)
        after = _json_regular(stream.fileno())
        if len(raw) > 65536 or not _json_unchanged(before, after) or after.st_uid != before.st_uid:
            raise ValueError("graphics opt-in changed or exceeded its byte limit")
    config = json.loads(raw, object_pairs_hook=_unique)
    for directory in (root.parent, root):
        info = directory.lstat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o077:
            raise ValueError("graphics infrastructure requires private owned executor/attempt directories")
    if (
        not isinstance(config, dict)
        or set(config) != {"schema", "node_id", "campaign_attempt_prefix", "source_home"}
        or config["schema"] != "robotactile.guardian-graphics-profile.v1"
        or not isinstance(config["campaign_attempt_prefix"], str)
        or not config["campaign_attempt_prefix"].strip()
        or not isinstance(config["source_home"], str)
        or not Path(config["source_home"]).is_absolute()
    ):
        raise ValueError("invalid graphics infrastructure opt-in")
    owner = ExecutionOwner.from_dict(manifest["owner"])
    if (
        owner.sha256 != manifest["owner_sha256"]
        or owner.node_id != config["node_id"]
        or identity.home != config["source_home"]
        or identity.mode != "current"
        or identity.uid != os.geteuid()
    ):
        raise ValueError("graphics opt-in owner/source HOME identity mismatch")
    if not re.fullmatch(r"GPU-[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}", owner.gpu_uuid):
        raise ValueError("graphics profile requires a full physical GPU UUID")
    argv = manifest["recipe"]["argv"]
    if argv.count("--request") != 1 or "robotactile.worker" not in argv:
        raise ValueError("graphics opt-in requires the original worker request")
    if any(arg.startswith("HOME=") for arg in argv):
        raise ValueError("frozen runtime overrides HOME; graphics view cannot apply")
    request_path = Path(argv[argv.index("--request") + 1])
    if not request_path.is_absolute():
        raise ValueError("absolute worker request required")
    request = read_json(request_path, max_bytes=4 * 1024**2)
    binding = ExecutionBinding.from_dict(request["binding"])
    if (
        request.get("schema") != "robotactile.worker-request.v1"
        or request.get("owner_sha256") != owner.sha256
        or binding.sha256 != owner.binding_sha256
        or binding.host != owner.node_id
        or not binding.attempt_id.startswith(config["campaign_attempt_prefix"])
    ):
        raise ValueError("graphics opt-in does not match the original campaign binding")
    query = subprocess.run(
        ["/usr/bin/nvidia-smi", "-q", "-x"],
        check=True, capture_output=True, text=True, timeout=10,
    )
    try:
        devices = ET.fromstring(query.stdout)
    except ET.ParseError as exc:
        raise ValueError("invalid nvidia-smi XML GPU inventory") from exc
    matches = [gpu for gpu in devices.findall("gpu")
               if (gpu.findtext("uuid") or "").strip() == owner.gpu_uuid]
    minor_text = (matches[0].findtext("minor_number") or "").strip() if len(matches) == 1 else ""
    if not minor_text.isdecimal():
        raise ValueError("exact owner GPU UUID has no unique minor number")
    minor = int(minor_text)
    if not 0 <= minor < 32:
        raise ValueError("owner GPU minor exceeds supported EGL mask width")
    original_home = Path(identity.home)
    if not original_home.is_dir() or original_home.stat().st_uid != identity.uid:
        raise ValueError("original HOME is not owned by the execution identity")
    view = root / "graphics-home"
    view.mkdir(mode=0o700)
    nv = view / ".nv"
    nv.mkdir(mode=0o700)
    links = {}
    for source in original_home.iterdir():
        if source.name == ".nv":
            continue
        target = view / source.name
        target.symlink_to(source)
        links[str(target)] = str(source)
    excluded_profiles = {"nvidia-application-profiles-rc"}
    original_nv = original_home / ".nv"
    if original_nv.exists():
        if not original_nv.is_dir():
            raise ValueError("original .nv is not a directory")
        for source in original_nv.iterdir():
            if source.name in excluded_profiles:
                continue
            target = nv / source.name
            target.symlink_to(source)
            links[str(target)] = str(source)
    mask = 1 << minor
    profile = {
        "profiles": [{"name": "robotactile-owner", "settings": ["EGLVisibleDGPUDevices", mask]}],
        "rules": [{"pattern": [], "profile": "robotactile-owner"}],
    }
    write_private_json(nv / "nvidia-application-profiles-rc", profile)
    write_private_json(root / "graphics-profile-receipt.json", {
        "schema": "robotactile.guardian-graphics-receipt.v1",
        "owner_sha256": owner.sha256,
        "binding_sha256": binding.sha256,
        "attempt_id": binding.attempt_id,
        "config_sha256": content_hash(config),
        "source_home": identity.home,
        "private_home": str(view),
        "gpu_uuid": owner.gpu_uuid,
        "minor_number": minor,
        "egl_visible_dgpu_mask": mask,
        "profile_sha256": content_hash(profile),
        "links": links,
        "excluded_original_nv_profiles": sorted(excluded_profiles),
        "compatibility_boundary": "Existing entries link to original absolute paths; HOME string, new home entries, and NVIDIA profiles differ. No arbitrary HOME equivalence or render isolation guarantee.",
        "cache_environment": "Existing environment and frozen recipe cache overrides are preserved.",
    })
    return {"HOME": str(view), "__GL_APPLICATION_PROFILE": "1"}


def write_json(path: Path, document: dict) -> None:
    temporary = path.with_suffix(".tmp")
    with temporary.open("w") as stream:
        json.dump(document, stream, allow_nan=False)
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(temporary, path)
    fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def process_identity(pid: int) -> tuple[int, str, str]:
    # comm may contain spaces or closing parentheses. Field 22 is starttime.
    fields = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()
    return int(fields[1]), fields[19], fields[0]  # ppid, starttime, state


def set_subreaper() -> None:
    libc = ctypes.CDLL(None, use_errno=True)
    if libc.prctl(36, 1, 0, 0, 0) != 0:  # PR_SET_CHILD_SUBREAPER
        raise OSError(ctypes.get_errno(), "cannot enable child subreaper")
    if libc.prctl(38, 1, 0, 0, 0) != 0:  # PR_SET_NO_NEW_PRIVS
        raise OSError(ctypes.get_errno(), "cannot set no_new_privs")


def _root_identity(
    root_pid: int | None, expected_starttime: str | None
) -> tuple[int, str]:
    if root_pid is not None and expected_starttime is None:
        raise ValueError("explicit root requires expected_starttime")
    root = os.getpid() if root_pid is None else root_pid
    if type(root) is not int or root <= 0:
        raise ValueError("positive root PID required")
    _, starttime, state = process_identity(root)
    if state in {"Z", "X"} or (
        expected_starttime is not None and starttime != expected_starttime
    ):
        raise ProcessLookupError("guardian root identity changed")
    return root, starttime


def _descendant_snapshot(root: int, starttime: str) -> dict[int, tuple[int, str, str]]:
    # /proc/*/stat exists even when CONFIG_PROC_CHILDREN is unavailable.
    # Read only minimal process metadata; permission/visibility errors are unknown,
    # never an empty owned tree. Concurrent exits are retried on the next pass.
    identities = {}
    children: dict[int, list[int]] = {}
    for path in Path("/proc").iterdir():
        if not path.name.isdigit():
            continue
        pid = int(path.name)
        try:
            identity = process_identity(pid)
        except (FileNotFoundError, ProcessLookupError):
            continue
        identities[pid] = identity
        children.setdefault(identity[0], []).append(pid)
    _root_identity(root, starttime)
    if root not in identities or identities[root][1] != starttime:
        raise ProcessLookupError("guardian root missing from process snapshot")
    selected = {root: identities[root]}
    pending = [root]
    while pending:
        for child in children.get(pending.pop(), ()):
            if child not in selected:
                selected[child] = identities[child]
                pending.append(child)
    return selected


def _still_owned(
    pid: int, root: int, identities: dict[int, tuple[int, str, str]]
) -> bool:
    starttime = identities[root][1]
    _root_identity(root, starttime)
    while pid != root:
        try:
            current = process_identity(pid)
        except (FileNotFoundError, ProcessLookupError):
            return False
        if current[:2] != identities[pid][:2]:
            return False  # PID reuse or reparenting: rebuild the tree next pass.
        pid = current[0]
    _root_identity(root, starttime)
    return True


def descendants(
    *, root_pid: int | None = None, expected_starttime: str | None = None
) -> dict[int, str]:
    """Select only a bound guardian's lineage; emptiness is not cleanup proof."""
    root, starttime = _root_identity(root_pid, expected_starttime)
    identities = _descendant_snapshot(root, starttime)
    return {
        pid: identity[1]
        for pid, identity in identities.items()
        if pid != root and _still_owned(pid, root, identities)
    }


def signal_descendants(
    sig: int, *, root_pid: int | None = None, expected_starttime: str | None = None
) -> None:
    """Signal only identity-rechecked descendants, never the guardian itself."""
    root, starttime = _root_identity(root_pid, expected_starttime)
    identities = _descendant_snapshot(root, starttime)
    for pid in identities:
        if pid == root:
            continue
        fd = None
        try:
            fd = os.pidfd_open(pid)
            if _still_owned(pid, root, identities):
                signal.pidfd_send_signal(fd, sig)
        except (FileNotFoundError, ProcessLookupError):
            pass
        finally:
            if fd is not None:
                os.close(fd)


def reap(main_pid: int | None, exit_code: int | None) -> tuple[bool, int | None]:
    while True:
        try:
            pid, status = os.waitpid(-1, os.WNOHANG)
        except ChildProcessError:
            return True, exit_code
        if pid == 0:
            return False, exit_code
        if pid == main_pid:
            exit_code = os.waitstatus_to_exitcode(status)


def _supervise(
    root: Path, manifest: dict, status: dict, main_pid: int | None,
    close_requested: Callable[[], bool],
) -> int:
    """Keep the reaper alive after a fork, including guardian-side failures."""
    closing_at = time.monotonic() if status.get("failure") else None
    exit_code = status.get("worker_exit_code")
    last_stage = "running"
    while True:
        empty, exit_code = reap(main_pid, exit_code)
        if empty:
            status.update(
                terminal=True,
                children_reaped=True,
                exit_code=70 if status.get("failure") else exit_code,
                worker_exit_code=exit_code,
                stage="reaped",
            )
            try:
                write_json(root / "status.json", status)
            except OSError as exc:
                print(json.dumps({**status, "status_persistence_error": str(exc)}), file=sys.stderr, flush=True)
                return 70
            return 0
        now = time.monotonic()
        # The controller may disappear. Runtime and cleanup deadlines remain
        # here, fixed before launch; reopening a controller cannot extend them.
        force = (root / "stop.request").exists()
        close = (
            close_requested()
            or force
            or (root / "close.request").exists()
            or exit_code is not None
            or now >= manifest["runtime_deadline"]
        )
        if close and closing_at is None:
            closing_at = now
        if closing_at is not None:
            force = force or now - closing_at >= manifest["close_grace_s"]
            stage = "killing" if force else "closing"
            if now - closing_at > manifest["close_grace_s"] + manifest["stop_s"]:
                stage = "stuck"
            try:
                signal_descendants(signal.SIGKILL if force else signal.SIGTERM)
            except OSError as exc:
                # Unknown process visibility is not successful cleanup. Keep the
                # reaper alive for eventual recovery instead of spawning another.
                status["error"] = f"{type(exc).__name__}: {exc}"
                stage = "stuck"
            if stage != last_stage:
                status.update(stage=stage, exit_code=exit_code)
                try:
                    write_json(root / "status.json", status)
                except OSError as exc:
                    status.setdefault("failure", {"phase": status["launch_phase"], "stage": "status_persistence",
                                                  "type": type(exc).__name__, "message": str(exc)})
                    status["error"] = f"{type(exc).__name__}: {exc}"
                last_stage = stage
        time.sleep(0.1 if last_stage != "stuck" else 1.0)


def run(root: Path) -> int:
    """Persist startup failures; ECHILD alone closes the owned lifecycle."""
    me = os.getpid()
    manifest: dict = {}
    status = {
        "owner_sha256": None,
        "invocation_id": None,
        "guardian_pid": me,
        "guardian_starttime": None,
        "terminal": False,
        "children_reaped": False,
        "exit_code": None,
        "stage": "starting",
        "launch_phase": "preparing",
        "worker_spawned": False,
    }
    pid = None
    descriptors = []
    requested = False
    startup_stage = "manifest"

    def close_requested(_sig: int, _frame: object) -> None:
        nonlocal requested
        requested = True

    try:
        manifest = json.loads((root / "manifest.json").read_text())
        status.update(owner_sha256=manifest["owner_sha256"], invocation_id=manifest["invocation_id"])
        startup_stage = "guardian_identity"
        status["guardian_starttime"] = process_identity(me)[1]
        write_json(root / "status.json", status)
        startup_stage = "subreaper"
        set_subreaper()  # Must succeed before any helper or worker can fork.
        signal.signal(signal.SIGTERM, close_requested)
        signal.signal(signal.SIGINT, close_requested)
        # Validate the existing cleanup budgets before a worker exists. They
        # remain the original manifest values, never renewed on recovery.
        startup_stage = "runtime_limits"
        deadline, grace, stop = (manifest[name] for name in ("runtime_deadline", "close_grace_s", "stop_s"))
        if any(type(value) not in (float, int) or not 0 < value < float("inf") for value in (deadline, grace, stop)):
            raise ValueError("finite positive original runtime/cleanup limits required")
        if time.monotonic() >= deadline or (root / "close.request").exists() or (root / "stop.request").exists() or requested:
            empty, _ = reap(None, None)
            if not empty:
                raise RuntimeError("unexpected descendants before worker spawn")
            status.update(terminal=True, children_reaped=True, exit_code=124, stage="reaped")
            write_json(root / "status.json", status)
            return 0
        startup_stage = "execution_identity"
        identity = resolve_identity(manifest["recipe"].get("user"))
        if "execution_identity" in manifest and identity != ExecutionIdentity.from_dict(manifest["execution_identity"]):
            raise ValueError("execution identity changed since manifest preparation")
        startup_stage = "graphics_environment"
        graphics_environment = _graphics_environment(root, manifest, identity)
        startup_stage = "worker_log_open"
        log = os.open(root / "worker.log", os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        descriptors.append(log)
        startup_stage = "worker_stderr_open"
        error_log = os.open(root / "worker.stderr.log", os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        descriptors.append(error_log)
        startup_stage = "fork"
        pid = os.fork()
        if pid == 0:
            try:
                signal.signal(signal.SIGTERM, signal.SIG_DFL)
                signal.signal(signal.SIGINT, signal.SIG_DFL)
                os.setsid()
                os.dup2(log, 1)
                os.dup2(error_log, 2)
                os.close(log)
                os.close(error_log)
                identity.apply()
                os.chdir(manifest["recipe"]["working_directory"])
                environment = {**os.environ, "HOME": identity.home, "USER": identity.name, "LOGNAME": identity.name,
                               "CUDA_VISIBLE_DEVICES": manifest["owner"]["gpu_uuid"], "ROBOTACTILE_EXECUTION_OWNER": manifest["owner_sha256"], **graphics_environment}
                argv = manifest["recipe"]["argv"]
                os.execve(argv[0], argv, environment)
            except BaseException as exc:
                try:
                    os.write(2, f"worker launch failed: {type(exc).__name__}: {exc}\n".encode())
                finally:
                    os._exit(127)
        status.update(launch_phase="child_spawned", worker_spawned=True, worker_pid=pid, stage="running")
        startup_stage = "child_spawned"
        for descriptor in descriptors:
            os.close(descriptor)
        descriptors.clear()
        write_json(root / "status.json", status)
        return _supervise(root, manifest, status, pid, lambda: requested)
    except BaseException as exc:
        status["failure"] = {"phase": status["launch_phase"], "stage": startup_stage,
                             "type": type(exc).__name__, "message": str(exc)}
        status["error"] = f"{type(exc).__name__}: {exc}"
        # A graphics helper may have spawned children even before the worker.
        # Never infer their absence from worker_spawned=False or a PID snapshot.
        empty, worker_exit = reap(pid, status.get("worker_exit_code"))
        if not empty:
            status.update(stage="closing", worker_exit_code=worker_exit)
            return _supervise(root, manifest, status, pid, lambda: True)
        status.update(terminal=True, children_reaped=True, stage="reaped", exit_code=70, worker_exit_code=worker_exit)
        try:
            write_json(root / "status.json", status)
        except OSError as persistence_error:
            # Storage failure cannot manufacture a durable terminal receipt.
            print(json.dumps({**status, "status_persistence_error": str(persistence_error)}), file=sys.stderr, flush=True)
            return 70
        return 0
    finally:
        for descriptor in descriptors:
            with suppress(OSError):
                os.close(descriptor)


if __name__ == "__main__":
    sys.exit(run(Path(sys.argv[1])))
