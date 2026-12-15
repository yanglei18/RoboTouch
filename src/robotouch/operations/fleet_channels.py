"""Borrow verified fleet-owned SSH channels without creating or closing masters."""

from __future__ import annotations

import hashlib
import json
import os
import shlex
import stat
import subprocess
import tempfile
from pathlib import Path

from robotouch.artifacts import read_json, read_queue_document
from robotouch.fleet import _ssh_options
from robotouch.protocol import content_hash


def command_argument(command: list[str], flag: str) -> str:
    if command.count(flag) != 1 or command.index(flag) + 1 == len(command):
        raise ValueError(f"launch command needs one {flag} argument")
    return command[command.index(flag) + 1]


def active_fleet(batch: Path, queue_sha256: str) -> tuple[Path, str, dict]:
    """Resolve declared fleet identity, independently of control liveness.

    The public batch service records its own resolved fleet path. Older services
    retain the launch-receipt contract; neither path creates or changes receipts.
    """
    try:
        service = read_json(batch / "control/batch-state/batch-service-status.json")
    except FileNotFoundError:
        service = {}
    if "fleet_path" in service:
        if (service.get("schema") != "robotactile.batch-service-status.v1"
                or service.get("queue_sha256") != queue_sha256):
            raise ValueError("batch service identity differs from the frozen queue")
        path = Path(service["fleet_path"])
        fleet_hash = service["fleet_sha256"]
    else:
        launch = json.loads((batch / "control/launch-receipt.json").read_bytes())
        path = Path(command_argument(launch["command"], "--fleet"))
        fleet_hash = launch["fleet_sha256"]
    if (not path.is_absolute() or path.is_symlink()
            or not path.resolve().is_relative_to(batch.resolve())):
        raise ValueError("current fleet is outside this batch")
    fleet = read_queue_document(path)
    if (content_hash(fleet) != fleet_hash
            or content_hash(fleet["queue"]) != queue_sha256):
        raise ValueError("current fleet or frozen queue differs from launch identity")
    names = [node["plan"]["node_id"] for node in fleet["nodes"]]
    if (not names or len(names) != len(set(names))
            or not set(names) <= set(fleet["queue"]["nodes"])):
        raise ValueError("fleet nodes must be a nonempty subset of the frozen queue")
    return path, hashlib.sha256(path.read_bytes()).hexdigest(), fleet


def discover_fleet_sockets(batch: Path, fleet: dict) -> dict[str, Path]:
    """Return only private sockets owned by the recorded live fleet child."""
    batch = batch.resolve()
    state = batch / "control/batch-state"
    status = json.loads((state / "batch-service-status.json").read_bytes())
    launch = json.loads((batch / "control/launch-receipt.json").read_bytes())
    command = launch["command"]
    if (len(command) < 4 or not Path(command[0]).is_absolute()
            or command[1:4] not in (["-m", "robotouch.cli", "batch-serve"],
                                    ["-m", "robotactile.cli", "batch-serve"])
            or command_argument(command, "--plan") != str(batch / "queue.json")
            or command_argument(command, "--state") != str(state)
            or status["fleet_sha256"] != launch["fleet_sha256"]
            or content_hash(fleet) != launch["fleet_sha256"]):
        raise ValueError("current service differs from its recorded batch identity")
    active = Path(command_argument(command, "--fleet"))
    fleet_status = Path(command_argument(command, "--fleet-status"))
    if (not active.is_absolute() or active.is_symlink()
            or not active.resolve().is_relative_to(batch)
            or fleet_status != state / "fleet-status.json"):
        raise ValueError("current fleet/status is outside the recorded batch")
    control = status["controls"]["fleet"]
    if control["returncode"] is not None or type(control["pid"]) is not int:
        raise ValueError("current fleet is not running")
    pid = control["pid"]
    rows: dict[int, tuple[int, str]] = {}
    output = subprocess.check_output(
        ["ps", "-axo", "pid=,ppid=,command="], text=True, timeout=10
    )
    for line in output.splitlines():
        fields = line.strip().split(None, 2)
        if len(fields) == 3:
            rows[int(fields[0])] = (int(fields[1]), fields[2])
    if (launch["pid"] not in rows or shlex.split(rows[launch["pid"]][1]) != command
            or pid not in rows or rows[pid][0] != launch["pid"]):
        raise ValueError("current fleet is not a child of the recorded service")
    expected = [command[0], "-m", command[2], "supervise", "--fleet",
                "--config", str(active), "--status", str(fleet_status)]
    if shlex.split(rows[pid][1]) != expected:
        raise ValueError("current fleet PID does not match the exact batch command")
    sockets: dict[str, Path] = {}
    for node in fleet["nodes"]:
        candidates = []
        for parent, raw in rows.values():
            if parent != pid:
                continue
            try:
                argv = shlex.split(raw)
                if (not argv or Path(argv[0]).name != "ssh" or "-M" not in argv
                        or "-N" not in argv or argv[-1] != node["ssh"]["host"]
                        or argv[argv.index("-p") + 1] != str(node["ssh"]["port"])):
                    continue
                # ps renders ProxyCommand without retaining its argv quoting;
                # the outer port comes first. Ignore default '-S none' and
                # select the single actual fleet-owned private socket.
                paths = [Path(argv[index + 1]) for index, arg in enumerate(argv[:-1])
                         if arg == "-S" and argv[index + 1].startswith("/tmp/rbt-ssh-")]
                if len(paths) != 1:
                    continue
                path = paths[0]
                if (path.parent.parent != Path("/tmp") or path.name != "control"
                        or not path.parent.name.startswith("rbt-ssh-")):
                    continue
                directory, info = path.parent.lstat(), path.lstat()
                if (stat.S_ISDIR(directory.st_mode) and directory.st_uid == os.geteuid()
                        and directory.st_mode & 0o077 == 0
                        and stat.S_ISSOCK(info.st_mode) and info.st_uid == os.geteuid()):
                    candidates.append(path)
            except (OSError, ValueError, IndexError):
                continue
        if len(candidates) == 1:
            sockets[node["plan"]["node_id"]] = candidates[0]
    return sockets


class ExistingFleetChannels:
    """Read-only callers borrow channels; discovery is refreshed for every read.

    The caller supplies trusted read-only Python. This transport is not a sandbox.
    It never forwards ports, creates masters, or signals the fleet service.
    """

    def __init__(self, batch: Path, fleet: dict):
        self.batch = batch.resolve()
        self.fleet = fleet

    def remote(self, node: dict, code: str, phase: str, timeout: float = 120) -> bytes:
        sockets = discover_fleet_sockets(self.batch, self.fleet)
        name = node["plan"]["node_id"]
        if name not in sockets:
            raise ConnectionError("no unique verified fleet-owned master; no new SSH fallback")
        if node not in self.fleet["nodes"]:
            raise ValueError("requested node is not part of the verified fleet")
        command = [
            *_ssh_options(node, proxy=False), "-S", str(sockets[name]),
            "-o", "ProxyCommand=false", "-o", "ProxyJump=none",
            "-o", "ControlMaster=no", "-o", "ControlPersist=no",
            node["ssh"]["host"], shlex.join([node["python"], "-B", "-c", code]),
        ]
        with tempfile.TemporaryFile() as stdout, tempfile.TemporaryFile() as stderr:
            # Timeout reaps only this command-channel child, never its borrowed master.
            result = subprocess.run(command, stdin=subprocess.DEVNULL, stdout=stdout,
                                    stderr=stderr, timeout=timeout, check=False)
            if result.returncode:
                stderr.seek(0)
                detail = stderr.read(8192).decode(errors="replace")
                raise ConnectionError(f"{phase}: SSH channel exited {result.returncode}: {detail}")
            stdout.seek(0)
            payload = stdout.read(1024 * 1024 + 1)
            if len(payload) > 1024 * 1024:
                raise ValueError(f"{phase}: read-only reply exceeds 1 MiB")
            return payload
