"""Node-local endpoint placement and read-only listener ownership evidence."""

from __future__ import annotations

import errno
import fcntl
import os
import socket
import stat
import subprocess
import sys
import tempfile
from pathlib import Path


class EndpointConflict(OSError):
    def __init__(self, message: str) -> None:
        super().__init__(errno.EADDRINUSE, message)


class EndpointReservation:
    """Keep a framework lock through service close; hand off the socket at spawn.

    The socket protects selection only. The private flock coordinates framework
    launchers after handoff, but cannot exclude a competing external bind.
    """

    def __init__(self, port: int = 0) -> None:
        root = Path(tempfile.gettempdir()) / f"robotactile-endpoints-{os.getuid()}"
        root.mkdir(mode=0o700, exist_ok=True)
        metadata = root.lstat()
        if (
            not stat.S_ISDIR(metadata.st_mode)
            or metadata.st_uid != os.getuid()
            or stat.S_IMODE(metadata.st_mode) & 0o077
        ):
            raise ValueError("endpoint reservations require a private owned directory")
        self.socket = socket.socket()
        self.fd: int | None = None
        try:
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            self.socket.bind(("127.0.0.1", port))
            self.socket.listen()
            self.port = self.socket.getsockname()[1]
            self.fd = os.open(
                root / f"{self.port}.lock",
                os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW,
                0o600,
            )
            try:
                fcntl.flock(self.fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                raise EndpointConflict(
                    "endpoint reserved by another framework attempt"
                ) from exc
        except BaseException:
            self.close()
            raise

    def handoff(self) -> None:
        self.socket.close()

    def close(self) -> None:
        self.socket.close()
        if self.fd is not None:
            os.close(self.fd)
            self.fd = None


def command_with_port(
    command: list[str], configured_port: int, actual_port: int
) -> list[str]:
    """Rewrite one explicit placement argument, never arbitrary command text."""
    result = list(command)
    replacements = 0
    configured_endpoint = f"tcp://127.0.0.1:{configured_port}"
    actual_endpoint = f"tcp://127.0.0.1:{actual_port}"
    for index, argument in enumerate(command):
        if (
            index
            and command[index - 1] == "--port"
            and argument == str(configured_port)
        ):
            result[index] = str(actual_port)
            replacements += 1
        elif argument in {f"--port={configured_port}", f"port={configured_port}"}:
            result[index] = argument.partition("=")[0] + "=" + str(actual_port)
            replacements += 1
        elif (
            index
            and command[index - 1] in {"--bind", "--endpoint"}
            and argument == configured_endpoint
        ):
            result[index] = actual_endpoint
            replacements += 1
        elif argument in {
            f"--bind={configured_endpoint}",
            f"--endpoint={configured_endpoint}",
        }:
            result[index] = argument.partition("=")[0] + "=" + actual_endpoint
            replacements += 1
    if replacements != 1:
        raise ValueError(
            "service requires exactly one explicit --port/port= or "
            "localhost TCP --bind/--endpoint placement argument"
        )
    return result


def process_tree(pid: int, *, include_group: bool = False) -> set[int]:
    """Observe ancestry only; never signal or adopt these processes."""
    parents: dict[int, int] = {}
    groups: dict[int, int] = {}
    if sys.platform == "linux":
        for directory in Path("/proc").iterdir():
            if not directory.name.isdigit():
                continue
            try:
                fields = (directory / "stat").read_text().rpartition(")")[2].split()
                parents[int(directory.name)] = int(fields[1])
                groups[int(directory.name)] = int(fields[2])
            except (OSError, ValueError, IndexError):
                continue
    else:
        result = subprocess.run(
            ["/bin/ps", "-axo", "pid=,ppid=,pgid="],
            check=True,
            capture_output=True,
            text=True,
            timeout=2,
        )
        for line in result.stdout.splitlines():
            row = line.split()
            if len(row) == 3:
                parents[int(row[0])] = int(row[1])
                groups[int(row[0])] = int(row[2])
    descendants = {pid} if pid in parents else set()
    if include_group:
        descendants.update(child for child, group in groups.items() if group == pid)
    while True:
        found = {child for child, parent in parents.items() if parent in descendants}
        if found <= descendants:
            return descendants
        descendants.update(found)


def listener_owned(port: int, pids: set[int]) -> bool:
    """Require the effective listening socket to belong to this service tree."""
    if not pids:
        return False
    if sys.platform == "linux":
        inodes = set()
        for name in ("tcp", "tcp6"):
            for line in (Path("/proc/net") / name).read_text().splitlines()[1:]:
                fields = line.split()
                if fields[3] == "0A" and int(fields[1].partition(":")[2], 16) == port:
                    inodes.add(fields[9])
        owned = set()
        for pid in pids:
            try:
                descriptors = list((Path("/proc") / str(pid) / "fd").iterdir())
            except OSError:
                continue
            for descriptor in descriptors:
                try:
                    target = os.readlink(descriptor)
                except OSError:
                    continue
                if target.startswith("socket:[") and target[8:-1] in inodes:
                    owned.add(target[8:-1])
        return bool(inodes) and inodes <= owned
    result = subprocess.run(
        ["/usr/sbin/lsof", "-nP", f"-iTCP:{port}", "-sTCP:LISTEN", "-Fp"],
        capture_output=True,
        text=True,
        timeout=2,
    )
    if result.returncode not in (0, 1):
        raise OSError("listener ownership observation failed")
    listeners = {
        int(line[1:]) for line in result.stdout.splitlines() if line.startswith("p")
    }
    return bool(listeners) and listeners <= pids
