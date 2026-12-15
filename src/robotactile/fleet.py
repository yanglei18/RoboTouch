"""SSH dispatch of existing node plans, not a second experiment scheduler.

Static placements never migrate; queue placements are assigned only at claim.
SSH starts/reuses one finite node controller
and subsequently reads its status; only that controller claims or publishes.
Connection failure is unknown state, never evidence that an attempt stopped.
"""

from __future__ import annotations

import argparse
import errno
import fcntl
import json
import math
import os
import re
import shlex
import signal
import stat
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import contextmanager
from copy import deepcopy
from pathlib import Path
from typing import Callable

from robotactile.artifacts import (
    MAX_QUEUE_DOCUMENT_BYTES,
    read_json,
    read_queue_document,
    write_json,
)
from robotactile.continuation import plan_accepted_index
from robotactile.controller_status import terminal_ready
from robotactile.protocol import FrozenProtocol, content_hash, require_sha256
from robotactile.results import ExecutionBinding
from robotactile.runtime import PythonRuntime, load_runtimes

SCHEMA = "robotactile.fleet-plan.v1"
QUEUE_SCHEMA = "robotactile.queue-fleet.v1"
QUEUE_NODE_SCHEMA = "robotactile.queue-node.v1"
REPLY_SCHEMA = "robotactile.node-tick.v1"
# Node status contains the finite queue's attempt history, just like the
# retained fleet document. Use the same bounded document budget end to end;
# a smaller wire-only limit made healthy, growing batches terminate fleet.
_MAX_REPLY_BYTES = MAX_QUEUE_DOCUMENT_BYTES


def _absolute(value: object) -> None:
    if not isinstance(value, str) or not Path(value).is_absolute() or "\0" in value:
        raise ValueError("deployment paths must be absolute strings")


def validate_fleet(document: dict) -> FrozenProtocol | dict[str, FrozenProtocol]:
    """Check a static partition before contacting any node. No files are written."""
    queued = isinstance(document, dict) and document.get("schema") == QUEUE_SCHEMA
    execution_queue = None
    if queued:
        from robotactile.execution_topology import (
            effective_execution_plan, load_execution_topology,
        )

        execution_queue = effective_execution_plan(
            document["queue"], load_execution_topology(document["queue"])
        )
    if (
        not isinstance(document, dict)
        or set(document)
        != (
            {"schema", "nodes", "poll_s", "command_timeout_s", "queue"}
            if queued
            else {"schema", "nodes", "poll_s", "command_timeout_s"}
        )
        or document["schema"] not in {SCHEMA, QUEUE_SCHEMA}
    ):
        raise ValueError("expected a robotactile.fleet-plan.v1 document")
    for key in ("poll_s", "command_timeout_s"):
        value = document[key]
        if type(value) not in (int, float) or not math.isfinite(value) or value <= 0:
            raise ValueError(f"{key} must be finite and positive")
    nodes = document["nodes"]
    if not isinstance(nodes, list) or not nodes:
        raise ValueError("fleet needs at least one explicit node plan")
    protocols, owners, gpu_owners, identities, endpoints = {}, {}, {}, set(), set()
    accepted_indices = set()
    for node in nodes:
        required = {"plan", "plan_path", "ssh", "python", "pythonpath"}
        optional = {
            "runtime_path",
            "runtime_sha256",
            "control_dir",
            "coordinator_local_port",
            "transport",
        }
        if (
            not isinstance(node, dict)
            or not required <= node.keys()
            or node.keys() - required - optional
        ):
            raise ValueError(
                "node needs plan/plan_path/ssh/python/pythonpath and optional pinned runtime"
            )
        _absolute(node["plan_path"])
        if node.get("transport", "ssh") not in {"ssh", "local"}:
            raise ValueError("node transport must be ssh or local")
        if node.get("transport") == "local" and "coordinator_local_port" in node:
            raise ValueError("local transport cannot declare an SSH coordinator forward")
        if "control_dir" in node:
            _absolute(node["control_dir"])
        if "coordinator_local_port" in node and (
            not queued
            or type(node["coordinator_local_port"]) is not int
            or not 1 <= node["coordinator_local_port"] <= 65535
        ):
            raise ValueError(
                "coordinator_local_port requires a queue fleet and port 1..65535"
            )
        PythonRuntime.from_dict(
            {"python": node["python"], "pythonpath": node["pythonpath"]}
        )
        if ("runtime_path" in node) != ("runtime_sha256" in node):
            raise ValueError(
                "runtime_path and runtime_sha256 must be supplied together"
            )
        if "runtime_path" in node:
            _absolute(node["runtime_path"])
            require_sha256(node["runtime_sha256"])
        ssh = node["ssh"]
        if (
            not isinstance(ssh, dict)
            or not {"host", "port"} <= ssh.keys()
            or ssh.keys() - {"host", "port", "user", "identity_file", "proxy_jump"}
        ):
            raise ValueError(
                "ssh needs host/port and optional user/identity_file/proxy_jump"
            )
        if not isinstance(ssh["host"], str) or not re.fullmatch(
            r"[A-Za-z0-9][A-Za-z0-9_.:%-]*", ssh["host"]
        ):
            raise ValueError(
                "ssh host must be an address or configured alias, not options"
            )
        if type(ssh["port"]) is not int or not 1 <= ssh["port"] <= 65535:
            raise ValueError("invalid SSH port")
        if "user" in ssh and (
            not isinstance(ssh["user"], str)
            or not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]*", ssh["user"])
        ):
            raise ValueError("invalid SSH user")
        if "identity_file" in ssh:
            _absolute(ssh["identity_file"])
        if "proxy_jump" in ssh:
            jump = ssh["proxy_jump"]
            match = (
                re.fullmatch(
                    r"(?:[A-Za-z0-9_][A-Za-z0-9_.-]*@)?"
                    r"(?:[A-Za-z0-9][A-Za-z0-9_.-]*|\[[A-Fa-f0-9:%]+\])"
                    r"(?::([0-9]+))?",
                    jump,
                )
                if isinstance(jump, str)
                else None
            )
            if (
                match is None
                or jump == "none"
                or (
                    match.group(1) is not None and not 1 <= int(match.group(1)) <= 65535
                )
            ):
                raise ValueError(
                    "proxy_jump must be a safe single [user@]host[:port] target"
                )
        endpoint = (ssh["host"], ssh["port"])
        if endpoint in endpoints:
            raise ValueError(
                "one node plan per SSH endpoint; put all lanes in that plan"
            )
        endpoints.add(endpoint)
        plan = node["plan"]
        if queued:
            queue = document["queue"]
            from robotactile.coordinator import validate_queue

            validate_queue(queue)
            node_id = plan["node_id"]
            if (
                plan.get("schema") != "robotactile.queue-node.v1"
                or plan["queue_sha256"] != content_hash(queue)
                or node_id not in execution_queue["nodes"]
                or plan["controller_state"]
                != execution_queue["nodes"][node_id]["controller_state"]
                or plan["planned_groups"] != len(queue["groups"])
                or node_id in identities
            ):
                raise ValueError("queue node differs from its frozen declaration")
            identities.add(node_id)
            _absolute(plan["token_file"])
            from urllib.parse import urlsplit

            address = urlsplit(plan["coordinator_url"])
            if address.scheme != "http" or address.hostname not in {
                "127.0.0.1",
                "localhost",
                "::1",
            }:
                raise ValueError("queue coordinator needs a private SSH tunnel")
            if (
                address.port is not None
                and not 1 <= address.port <= 65535
                or address.username is not None
                or address.password is not None
                or address.path not in {"", "/"}
                or address.query
                or address.fragment
            ):
                raise ValueError(
                    "queue coordinator needs a loopback HTTP origin and valid port"
                )
            continue
        if (
            not isinstance(plan, dict)
            or plan.get("schema") != "robotactile.supervised-plan.v1"
        ):
            raise ValueError("fleet embeds existing supervised node plans only")
        # Dispatch and status reads need no worker or model dependencies. Import
        # these only when validating a static scientific execution plan.
        from robotactile.controller import Job
        from robotactile.qualification_runtime import supervised_protocol

        protocol = supervised_protocol(plan)
        index = plan_accepted_index(plan)
        accepted_indices.add(index.descriptor["sha256"] if index is not None else None)
        protocols[protocol.sha256] = protocol
        node_id = plan["node_id"]
        if not isinstance(node_id, str) or not node_id or node_id in identities:
            raise ValueError("node_id must be nonempty and unique")
        identities.add(node_id)
        if not plan["jobs"]:
            raise ValueError("node plan must have explicit jobs")
        cohort = set(protocol.group_keys())
        for raw in plan["jobs"]:
            job = Job(**{**raw, "binding": ExecutionBinding.from_dict(raw["binding"])})
            if job.binding.key not in cohort:
                raise ValueError("node placement is outside the frozen cohort")
            for catalog, key in ((owners, job.binding.key), (gpu_owners, job.gpu_uuid)):
                if catalog.setdefault(key, node_id) != node_id:
                    raise ValueError(
                        "groups and GPU UUIDs must have exactly one node owner"
                    )
    if queued:
        # Deployment may use a subset of the frozen infrastructure. Keep the
        # complete queue for history and cohort identity; omitted nodes are not
        # contacted or launched by this fleet.
        if not identities or not identities <= set(execution_queue["nodes"]):
            raise ValueError("fleet needs a nonempty subset of frozen queue nodes")
        return {
            FrozenProtocol.from_dict(c["protocol"]).sha256: FrozenProtocol.from_dict(
                c["protocol"]
            )
            for c in document["queue"]["contexts"]
        }
    if len(protocols) != 1:
        raise ValueError("all nodes must preserve the same frozen protocol")
    if len(accepted_indices) != 1:
        raise ValueError("all nodes must preserve the same historical accepted index")
    return next(iter(protocols.values()))


def build_fleet_plan(
    nodes: list[dict], *, poll_s: float = 2, command_timeout_s: float = 120
) -> dict:
    """Compose prepared node plans without changing placement, semantics or files.

    Each embedded plan must already exist unchanged at plan_path on its host.
    Hashes use canonical JSON content, not whitespace-sensitive file bytes.
    """
    document = dict(
        schema=SCHEMA,
        nodes=deepcopy(nodes),
        poll_s=poll_s,
        command_timeout_s=command_timeout_s,
    )
    validate_fleet(document)
    return document


def _ssh_options(
    node: dict, *, proxy: bool = True, connect_timeout_s: float = 90
) -> list[str]:
    ssh = node["ssh"]
    argv = [
        "ssh",
        "-F",
        "/dev/null",
        "-o",
        "BatchMode=yes",
        "-o",
        "IPQoS=none",
        "-o",
        "Compression=no",
        "-o",
        "ControlMaster=no",
        "-o",
        "ControlPersist=no",
        "-S",
        "none",
        "-o",
        f"ConnectTimeout={math.ceil(connect_timeout_s)}",
        "-o",
        "ServerAliveInterval=15",
        "-o",
        f"ServerAliveCountMax={max(3, math.ceil(connect_timeout_s / 15))}",
        "-p",
        str(ssh["port"]),
    ]
    if "user" in ssh:
        argv += ["-l", ssh["user"]]
    if "identity_file" in ssh:
        argv += ["-i", ssh["identity_file"]]
    if proxy and "proxy_jump" in ssh:
        match = re.fullmatch(
            r"(?:(?P<user>[A-Za-z0-9_][A-Za-z0-9_.-]*)@)?"
            r"(?P<host>[A-Za-z0-9][A-Za-z0-9_.-]*|\[[A-Fa-f0-9:%]+\])"
            r"(?::(?P<port>[0-9]+))?", ssh["proxy_jump"]
        )
        if match is None or not 1 <= int(match["port"] or 22) <= 65535:
            raise ValueError("invalid SSH proxy_jump")
        jump = {"host": match["host"].strip("[]"), "port": int(match["port"] or 22)}
        if match["user"]:
            jump["user"] = match["user"]
        if "identity_file" in ssh:
            jump["identity_file"] = ssh["identity_file"]
        child = [*_ssh_options({"ssh": jump}, proxy=False,
                              connect_timeout_s=connect_timeout_s),
                 "-o", "ProxyCommand=none", "-o", "ProxyJump=none"]
        if match["port"] is None:
            # Fleet transport is explicit; an omitted jump port is SSH's 22,
            # rather than a per-user configuration override.
            child[child.index("-p") + 1] = "22"
        # SSH expands percent tokens before invoking the shell; escape literal
        # identity paths and IPv6 scopes separately from the intended target.
        child = [value.replace("%", "%%") for value in child]
        child += ["-W", "[%h]:%p", jump["host"].replace("%", "%%")]
        argv += ["-o", "ProxyCommand=" + shlex.join(child)]
    return argv


def _ssh_command(node: dict, *, control_path: Path | None = None) -> list[str]:
    argv = _ssh_options(node, proxy=control_path is None)
    if control_path is not None:
        argv += [
            "-S",
            str(control_path),
            "-o",
            "ControlMaster=no",
            "-o",
            "ControlPersist=no",
            "-o",
            "ProxyCommand=false",
        ]
    if control_path is None:
        argv += _forward_options(node)
    # SSH itself is shell-free locally. Its remote shell receives one correctly
    # quoted argv, never interpolated Python code, JSON or credentials.
    return [*argv, node["ssh"]["host"], shlex.join(_node_command(node))]


def _node_command(node: dict) -> list[str]:
    """The same identity-checked launcher for local and SSH transports."""
    remote = [
        "/usr/bin/env",
        "-u",
        "PYTHONHOME",
        "-u",
        "LD_PRELOAD",
        "PYTHONPATH=" + ":".join(node["pythonpath"]),
        node["python"],
        "-m",
        "robotactile.fleet",
        "--node-plan",
        node["plan_path"],
        "--plan-sha256",
        content_hash(node["plan"]),
    ]
    if "runtime_path" in node:
        remote += [
            "--runtime",
            node["runtime_path"],
            "--runtime-sha256",
            node["runtime_sha256"],
        ]
    if "control_dir" in node:
        remote += ["--control-dir", node["control_dir"]]
    return remote


def _forward_options(node: dict) -> list[str]:
    """The owned master installs a forward once, never on observation channels."""
    if "coordinator_local_port" in node:
        from urllib.parse import urlsplit

        address = urlsplit(node["plan"]["coordinator_url"])
        port = address.port if address.port is not None else 80
        listen = "[::1]" if address.hostname == "::1" else "127.0.0.1"
        # Explicit opt-in keeps existing externally managed tunnels unchanged.
        return [
            "-o",
            "ExitOnForwardFailure=yes",
            "-R",
            f"{listen}:{port}:127.0.0.1:{node['coordinator_local_port']}",
        ]
    return []


def _ssh_error(returncode: int, detail: str) -> None:
    fatal = (
        "permission denied",
        "host key verification failed",
        "remote host identification has changed",
        "bad configuration option",
        "administratively prohibited",
    )
    if any(message in detail.lower() for message in fatal):
        raise PermissionError(f"SSH authentication/configuration failed: {detail}")
    if returncode != 255 and returncode >= 0:
        raise ValueError(f"node command exited {returncode}: {detail}")
    raise ConnectionError(f"SSH transport exited {returncode}: {detail}")


def _owner_alive_reply(state: dict) -> bool:
    """Only a verified launch identity permits waiting on unavailable telemetry."""
    owner = state.get("owner_alive")
    return (
        state.get("state") == "unknown"
        and isinstance(owner, dict)
        and set(owner) == {"pid", "process_identity", "started_at_unix"}
        and type(owner["pid"]) is int
        and owner["pid"] > 0
        and isinstance(owner["process_identity"], dict)
        and bool(owner["process_identity"])
        and type(owner["started_at_unix"]) in (int, float)
        and math.isfinite(owner["started_at_unix"])
        and owner["started_at_unix"] > 0
        and "batch" not in state
    )


def dispatch_node(
    node: dict, timeout_s: float, *, control_path: Path | None = None
) -> dict:
    """One bounded control-plane tick; a timeout never sends a kill to a model."""
    local = node.get("transport", "ssh") == "local"
    if local and (control_path is not None or "coordinator_local_port" in node):
        raise ValueError("local transport cannot use an SSH session or forward")
    with tempfile.TemporaryFile() as stdout, tempfile.TemporaryFile() as stderr:
        result = subprocess.run(
            _node_command(node)
            if local
            else _ssh_command(node, control_path=control_path),
            stdin=subprocess.DEVNULL,
            stdout=stdout,
            stderr=stderr,
            timeout=timeout_s,
            check=False,
        )
        if result.returncode:
            stderr.seek(0)
            detail = stderr.read(8192).decode(errors="replace")
            if local:
                raise ValueError(
                    f"local node command exited {result.returncode}: {detail}"
                )
            _ssh_error(result.returncode, detail)
        stdout.seek(0)
        payload = stdout.read(_MAX_REPLY_BYTES + 1)
        if len(payload) > _MAX_REPLY_BYTES:
            raise ValueError("node reply exceeds the control-plane size limit")
    reply = json.loads(payload)
    if (
        not isinstance(reply, dict)
        or reply.get("schema") != REPLY_SCHEMA
        or reply.get("plan_sha256") != content_hash(node["plan"])
    ):
        raise ValueError("node reply does not match the dispatched plan")
    if reply.get("state", {}).get("state") == "unknown" and not _owner_alive_reply(
        reply["state"]
    ):
        raise ConnectionError(reply["state"].get("reason", "node status unavailable"))
    return reply["state"]


def _transport_group_live(pgid: int) -> bool:
    """Read kernel process state without reaping our PGID-reserving leader."""
    result = subprocess.run(["ps", "-axo", "pid=,pgid=,stat="],
                            capture_output=True, text=True, check=True, timeout=2)
    for line in result.stdout.splitlines():
        pid, group, state = line.split(None, 2)
        if int(group) == pgid and not state.startswith("Z"):
            return True
    return False


def _close_transport_group(process: subprocess.Popen) -> None:
    """Close only the private session, retaining its unreaped leader as anchor.

    Do not poll/wait the leader before signalling: an unreaped child reserves its
    PID even after exit, so its process group cannot be reused by another job.
    """
    if process.returncode is not None:
        # poll() detects an exited master before the normal reconnect path.
        # Its PID no longer anchors the group: never signal that numeric PGID.
        # A group with no live members needs no cleanup; an occupied/reused
        # group remains unknown and must keep the reconnect gate closed.
        if _transport_group_live(process.pid):
            raise ConnectionError("reaped SSH leader still has an occupied group; no signal sent")
        return
    try:
        # Popen(start_new_session=True) established this exact PGID. On macOS
        # getpgid can report ESRCH for an exited but unreaped leader even while
        # its children still occupy the group, so do not use it as a liveness
        # test. The unreaped leader still reserves the numeric PID.
        os.killpg(process.pid, signal.SIGTERM)
        # Keep the leader unreaped during this bounded grace period. Even if it
        # exits first, a stuck ProxyCommand child remains in the owned group.
        time.sleep(0.2)
        os.killpg(process.pid, signal.SIGKILL)
    except ProcessLookupError:
        # No group remains; wait still reaps our exact child below.
        pass
    except PermissionError:
        # macOS returns EPERM for a group containing only unreaped zombies
        # (reproducible with /usr/bin/ssh -V). This is not evidence that the
        # group is dead: establish that separately before reaping our leader.
        # Any live member, or an inventory failure, must fail closed.
        if _transport_group_live(process.pid):
            raise
    deadline = time.monotonic() + 5
    while _transport_group_live(process.pid):
        if time.monotonic() >= deadline:
            raise ConnectionError("owned SSH group still has live members after cleanup")
        time.sleep(0.05)
    process.wait(timeout=5)


def _transport_command(node: dict, socket: Path) -> list[str]:
    return [*_ssh_options(node, proxy=False), "-S", str(socket),
            "-o", "ProxyCommand=false"]


def _bounded_transport(argv: list[str], timeout_s: float) -> bytes:
    if timeout_s <= 0:
        raise subprocess.TimeoutExpired("SSH transport readiness", timeout_s)
    with tempfile.TemporaryFile() as stdout, tempfile.TemporaryFile() as stderr:
        result = subprocess.run(argv, stdin=subprocess.DEVNULL, stdout=stdout,
                                stderr=stderr, timeout=timeout_s, check=False)
        stderr.seek(0)
        detail = stderr.read(8192).decode(errors="replace")
        if result.returncode:
            # Probe failures describe the transport, not a scientific worker.
            if result.returncode == 255:
                _ssh_error(result.returncode, detail)
            raise ConnectionError(f"SSH readiness probe failed: {detail}")
        stdout.seek(0)
        payload = stdout.read(8193)
        if len(payload) > 8192:
            raise ConnectionError("SSH readiness reply exceeds size limit")
        return payload


def _install_forward(node: dict, socket: Path, timeout_s: float) -> None:
    options = _forward_options(node)
    if options:
        # Mux -O forward replies only after the remote forwarding request is
        # acknowledged. The master itself starts without -R to avoid the race
        # between mux socket creation and the initial asynchronous confirmation.
        _bounded_transport([*_transport_command(node, socket), "-O", "forward",
                            *options, node["ssh"]["host"]], timeout_s)


def _probe_coordinator(node: dict, socket: Path, timeout_s: float) -> None:
    if "coordinator_local_port" not in node:
        return
    if timeout_s <= 0:
        raise subprocess.TimeoutExpired("coordinator reverse-path probe", timeout_s)
    from urllib.parse import urlsplit, urlunsplit

    address = urlsplit(node["plan"]["coordinator_url"])
    url = urlunsplit((address.scheme, address.netloc, "/healthz", "", ""))
    script = (
        "import json,sys,urllib.request; "
        "r=urllib.request.build_opener(urllib.request.ProxyHandler({})).open("
        "sys.argv[1],timeout=float(sys.argv[2])); "
        "b=r.read(8193); "
        "assert r.status==200 and len(b)<=8192; "
        "d=json.loads(b); "
        "assert isinstance(d,dict) and "
        "d.get('schema')=='robotactile.coordinator-health.v1' and "
        "d.get('queue_sha256')==sys.argv[3]; print('ready')"
    )
    remote = ["/usr/bin/env", "-u", "PYTHONHOME", "-u", "LD_PRELOAD",
              node["python"], "-c", script, url, str(timeout_s),
              node["plan"]["queue_sha256"]]
    reply = _bounded_transport([*_transport_command(node, socket),
                                node["ssh"]["host"], shlex.join(remote)], timeout_s)
    if reply.strip() != b"ready":
        raise ConnectionError("invalid coordinator reverse-path readiness reply")


def _needs_coordinator_probe(state: dict) -> bool:
    """Classify a dispatch reply, not an unvalidated status-file snapshot.

    observe_node/_node_status validate active snapshots against the remote
    process identity and remote clock before dispatch_node returns them. A
    second freshness comparison against this host's clock introduces clock
    skew. Stale remote snapshots arrive as starting/unknown owner replies;
    durable stopped snapshots retain their original terminal state.
    """
    return (
        state.get("state") in {"starting", "unknown"}
        or state.get("coordinator_available") is not True
    )


@contextmanager
def _ssh_session(node: dict):
    """Own one foreground master across ticks; never adopt a user's connection."""
    # Keep Unix socket names short on both macOS and Linux, even with a long TMPDIR.
    with (
        tempfile.TemporaryDirectory(prefix="rbt-ssh-", dir="/tmp") as root,
        tempfile.TemporaryFile() as errors,
    ):
        socket = Path(root) / "control"
        status = {"connections": 0, "close": "not_started"}
        process = None
        forwarded = False
        verified = False
        last_probe = None
        probe_failed_since = None

        def close_master() -> None:
            """Reap only our local Popen child; never signal remote owners."""
            nonlocal process, forwarded, verified, last_probe, probe_failed_since
            if process is None:
                return
            _close_transport_group(process)
            # Keep the handle/socket if reaping failed: do not duplicate a master.
            process = None
            forwarded = False
            verified = False
            last_probe = None
            probe_failed_since = None
            socket.unlink(missing_ok=True)
            status["close"] = "master_reaped"

        def tick(node: dict, timeout_s: float) -> dict:
            nonlocal process, forwarded, verified, last_probe, probe_failed_since
            # Connecting a slow jump host is not a controller observation. Give
            # establishment its own budget, also used by both SSH keepalives.
            connect_budget = max(600.0, timeout_s)
            deadline = time.monotonic() + connect_budget
            if process is None:
                errors.seek(0)
                errors.truncate()
                process = subprocess.Popen(
                    [
                        *_ssh_options(node, connect_timeout_s=connect_budget),
                        "-M",
                        "-N",
                        "-S",
                        str(socket),
                        "-o",
                        "ControlPersist=no",
                        "-o",
                        "ForkAfterAuthentication=no",
                        node["ssh"]["host"],
                    ],
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=errors,
                    start_new_session=True,
                )
                status["connections"] += 1
            while True:
                returncode = process.poll()
                if returncode is not None:
                    errors.seek(0)
                    detail = errors.read(8192).decode(errors="replace")
                    # Any master exit, including zero, is a lost transport,
                    # not a completed remote command. Preserve fatal SSH
                    # error classification and the existing reconnect backoff.
                    _ssh_error(
                        255,
                        f"SSH master exited (returncode={returncode}): {detail}",
                    )
                if socket.exists():
                    break
                if time.monotonic() >= deadline:
                    errors.seek(0)
                    detail = errors.read(8192).decode(errors="replace")
                    if detail:
                        _ssh_error(255, detail)
                    raise subprocess.TimeoutExpired(
                        "SSH connection readiness", timeout_s
                    )
                time.sleep(min(0.05, max(0, deadline - time.monotonic())))
            if not forwarded:
                _install_forward(node, socket, deadline - time.monotonic())
                forwarded = True
            if not verified:
                # Each new connection must pass the queue identity gate before
                # any controller dispatch. Use its remaining command budget,
                # not a second, shorter deadline that can interrupt bulk data.
                _probe_coordinator(node, socket, deadline - time.monotonic())
                verified = True
                last_probe = time.monotonic()
                status["coordinator_probe"] = "verified"
            deadline = time.monotonic() + timeout_s
            state = dispatch_node(node, timeout_s, control_path=socket)
            if "coordinator_local_port" not in node:
                return state
            if not _needs_coordinator_probe(state):
                probe_failed_since = None
                status["coordinator_probe"] = "observed_available"
                return state
            now = time.monotonic()
            # A healthy observation or successful probe clears this deadline.
            # Otherwise degraded diagnostics cannot preserve a broken path
            # indefinitely, even if little budget remains after dispatch.
            if probe_failed_since is not None and now - probe_failed_since >= 300:
                raise ConnectionError("coordinator reverse path unavailable for 300 seconds")
            remaining = deadline - now
            if remaining < 1:
                if probe_failed_since is None:
                    probe_failed_since = now
                status["coordinator_probe"] = "deferred"
                return state
            if now - last_probe < 60:
                return state
            probe_started = now
            probe_budget = min(60, remaining)
            if probe_failed_since is not None:
                probe_budget = min(probe_budget, 300 - (now - probe_failed_since))
            try:
                _probe_coordinator(node, socket, probe_budget)
            except (TimeoutError, ConnectionError, subprocess.TimeoutExpired) as exc:
                if probe_failed_since is None:
                    probe_failed_since = probe_started
                status["coordinator_probe"] = "degraded"
                # One slow diagnostic must not tear down active controller
                # requests sharing this same SSH connection.
                if time.monotonic() - probe_failed_since >= 300:
                    raise ConnectionError("coordinator reverse path unavailable for 300 seconds") from exc
            else:
                probe_failed_since = None
                status["coordinator_probe"] = "verified"
            finally:
                last_probe = time.monotonic()
            return state

        def send(node: dict, timeout_s: float) -> dict:
            try:
                return tick(node, timeout_s)
            except (TimeoutError, ConnectionError, subprocess.TimeoutExpired):
                close_master()
                raise

        try:
            yield send, status
        finally:
            if process is not None:
                try:
                    close_master()
                except (OSError, subprocess.TimeoutExpired) as exc:
                    status["close"] = f"close_failed:{type(exc).__name__}"


def _transient_transport_error(exc: Exception) -> bool:
    return isinstance(
        exc, (ConnectionError, TimeoutError, subprocess.TimeoutExpired)
    ) or (
        isinstance(exc, OSError)
        and exc.errno in {errno.EINTR, errno.EAGAIN, errno.ESTALE}
    )


def _batch(node: dict, state: dict) -> dict:
    if (
        not isinstance(state, dict)
        or not isinstance(state.get("batch"), dict)
        or not isinstance(state.get("lanes"), dict)
    ):
        raise ValueError("invalid node status")
    count = (
        node["plan"]["planned_groups"]
        if node["plan"]["schema"] == "robotactile.queue-node.v1"
        else len({content_hash(job["binding"]["key"]) for job in node["plan"]["jobs"]})
    )
    batch = state["batch"]
    if (
        batch["planned_groups"] != count
        or type(batch["accepted_groups"]) is not int
        or not 0 <= batch["accepted_groups"] <= count
        or type(batch["terminal"]) is not bool
        or type(batch["successful"]) is not bool
        or not isinstance(batch["unresolved_attempts"], list)
        or not isinstance(state["inflight_gpu_uuids"], list)
    ):
        raise ValueError("inconsistent node batch status")
    if any(not isinstance(row, dict) for row in state["lanes"].values()):
        raise ValueError("invalid node lane status")
    failed = any(
        row.get("state") == "controller_error" for row in state["lanes"].values()
    )
    terminal = terminal_ready(state) and not failed
    successful = terminal and batch["successful"] and batch["accepted_groups"] == count
    return {
        **batch,
        "terminal": terminal,
        "successful": successful,
        "controller_error": failed,
    }


def _recoverable_controller_error(state: dict) -> bool:
    """Only typed transient errors allow resuming the unchanged controller."""
    errors = [
        row for row in state.get("lanes", {}).values()
        if row.get("state") == "controller_error"
    ]
    return bool(errors) and all(row.get("retryable") is True for row in errors)


def _fleet_status(document: dict, protocol, rows: dict) -> dict:
    """Project retained node facts; transport loss never erases accepted counts."""
    queued = document["schema"] == QUEUE_SCHEMA
    known = [row["batch"] for row in rows.values() if row.get("batch") is not None]
    all_known = all(row["status"] == "observed" for row in rows.values())
    planned = (
        len(document["queue"]["groups"])
        if queued
        else sum(
            len({content_hash(job["binding"]["key"]) for job in node["plan"]["jobs"]})
            for node in document["nodes"]
        )
    )
    return {
        "schema": "robotactile.fleet-status.v1",
        "fleet_sha256": content_hash(document),
        "lineage": document.get("queue", {}).get(
            "lineage", "fleet-" + content_hash(document)[:12]
        ),
        "observed_at_unix": time.time(),
        "protocol_sha256": None if queued else protocol.sha256,
        "protocol_catalog": sorted(protocol) if queued else [protocol.sha256],
        "nodes": deepcopy(rows),
        "batch": {
            "planned_groups": planned,
            "cohort_groups": sum(len(p.group_keys()) for p in protocol.values())
            if queued
            else len(protocol.group_keys()),
            "accepted_groups_observed": max(
                (b["accepted_groups"] for b in known), default=0
            )
            if queued
            else sum(batch["accepted_groups"] for batch in known),
            "terminal": all_known and all(batch["terminal"] for batch in known),
            "successful": all_known and all(batch["successful"] for batch in known),
        },
        "formal_results_added": 0,
        "native_multi_node_qualified": False,
    }


def run_fleet_config(
    path: Path,
    *,
    once: bool = False,
    dispatch: Callable | None = None,
    status_path: Path | None = None,
    stop_event: threading.Event | None = None,
) -> dict:
    """Observe original controllers until terminal, explicit stop or fatal error.

    Transport recovery never creates a scientific retry. Each command is bounded;
    transient failures retain facts and reconnect with capped, interruptible backoff.
    ``once`` remains a finite observation including a bounded readiness window.
    """
    document = read_queue_document(path)
    protocol = validate_fleet(document)
    nodes = {node["plan"]["node_id"]: node for node in document["nodes"]}
    stop = stop_event if stop_event is not None else threading.Event()
    rows = {name: {"status": "unknown", "reason": "not_yet_observed"} for name in nodes}
    status_lock = threading.Lock()
    if status_path is not None:
        status_path = Path(status_path)
        if status_path.resolve() == Path(path).resolve():
            raise ValueError("fleet status cannot overwrite its immutable config")
        status_path.parent.mkdir(parents=True, exist_ok=True)
        if status_path.exists():
            retained = read_json(status_path, max_bytes=MAX_QUEUE_DOCUMENT_BYTES)
            if retained.get("fleet_sha256") != content_hash(document):
                raise ValueError("status belongs to a different fleet")
            for name, row in retained.get("nodes", {}).items():
                if name in rows and row.get("state") is not None:
                    rows[name] = {
                        **row,
                        "status": "unknown",
                        "reason": "awaiting_fresh_observation",
                    }

    def publish(name=None, row=None):
        with status_lock:
            if name is not None:
                if row["status"] in {"unknown", "starting"}:
                    # Preserve the last node state/timestamp while showing the
                    # current transport failure; it is not fresh completion.
                    row = {**rows[name], **row}
                rows[name] = row
            snapshot = _fleet_status(document, protocol, rows)
            if status_path is not None:
                write_json(status_path, snapshot, replace=True)
            return snapshot

    publish()

    def advance_with(node: dict, send: Callable) -> dict:
        # Each node owns one in-flight tick and its own transport backoff. A slow
        # SSH endpoint cannot delay another node's status observations.
        failures = 0
        readiness_deadline = None
        awaiting_readiness = False
        recovery_count = 0
        row = rows[node["plan"]["node_id"]]
        while not stop.is_set():
            try:
                timeout = document["command_timeout_s"]
                if awaiting_readiness and once:
                    timeout = min(timeout, readiness_deadline - time.monotonic())
                    if timeout <= 0:
                        row.update(
                            status="unknown", reason="controller_readiness_timeout"
                        )
                        publish(node["plan"]["node_id"], row)
                        return row
                state = send(node, timeout)
                if failures:
                    recovery_count += 1
                if state.get("state") == "starting" or _owner_alive_reply(state):
                    failures = 0
                    if not awaiting_readiness:
                        readiness_deadline = (
                            time.monotonic() + document["command_timeout_s"]
                        )
                    awaiting_readiness = True
                    row = {
                        "status": "starting"
                        if state.get("state") == "starting"
                        else "unknown",
                        "received_at_unix": time.time(),
                        "readiness": state,
                        "recovery_count": recovery_count,
                    }
                    if time.monotonic() >= readiness_deadline:
                        row.update(
                            status="unknown", reason="controller_readiness_timeout"
                        )
                        publish(node["plan"]["node_id"], row)
                        if once:
                            return row
                        readiness_deadline = (
                            time.monotonic() + document["command_timeout_s"]
                        )
                    publish(node["plan"]["node_id"], row)
                else:
                    awaiting_readiness = False
                    batch = _batch(node, state)
                    failures = 0
                    row = {
                        "status": "observed",
                        "received_at_unix": time.time(),
                        "batch": batch,
                        "state": state,
                        "consecutive_failures": 0,
                        "recovery_count": recovery_count,
                    }
                    publish(node["plan"]["node_id"], row)
                    if batch["terminal"] or (
                        batch["controller_error"]
                        and state.get("controller", {}).get("state") != "running"
                        and not _recoverable_controller_error(state)
                    ):
                        return row
            except (
                OSError,
                subprocess.TimeoutExpired,
                ValueError,
                KeyError,
                TypeError,
            ) as exc:
                failures += 1
                row = {
                    "status": "unknown",
                    "error_at_unix": time.time(),
                    "reason": f"{type(exc).__name__}: {exc}",
                    "consecutive_failures": failures,
                }
                if not _transient_transport_error(exc):
                    row["retryable"] = False
                    publish(node["plan"]["node_id"], row)
                    return row
            delay = min(30.0, document["poll_s"] * 2 ** min(5, max(0, failures - 1)))
            if awaiting_readiness and once:
                delay = min(delay, max(0, readiness_deadline - time.monotonic()))
            if failures:
                row.update(
                    retryable=True,
                    recovery_count=recovery_count,
                    next_retry_at_unix=time.time() + delay,
                )
                publish(node["plan"]["node_id"], row)
            if (once and not awaiting_readiness) or stop.wait(delay):
                break
        if stop.is_set():
            row = {**row, "status": "unknown", "reason": "observation_stopped"}
            publish(node["plan"]["node_id"], row)
        return row

    def advance(node: dict) -> dict:
        if dispatch is not None:
            return advance_with(node, dispatch)
        if node.get("transport", "ssh") == "local":
            return advance_with(node, dispatch_node)
        with _ssh_session(node) as (send, transport):
            row = advance_with(node, send)
        return {**row, "transport": transport}

    old = {}
    if threading.current_thread() is threading.main_thread():
        for sig in (signal.SIGTERM, signal.SIGINT):
            old[sig] = signal.signal(sig, lambda *_: stop.set())
    try:
        with ThreadPoolExecutor(
            max_workers=len(nodes), thread_name_prefix="robotactile-ssh"
        ) as pool:
            pending = {pool.submit(advance, node): name for name, node in nodes.items()}
            try:
                for future in as_completed(pending):
                    publish(pending[future], future.result())
            finally:
                # Stop observes ownership; it never signals remote workers.
                stop.set()
    finally:
        for sig, handler in old.items():
            signal.signal(sig, handler)
    return publish()


def _process_identity(pid: int) -> dict | None:
    """Read start identity, not just PID liveness; no process is signalled."""
    if type(pid) is not int or pid < 1:
        raise ValueError("invalid node controller PID")
    proc = Path("/proc")
    if proc.is_dir():
        try:
            text = (proc / str(pid) / "stat").read_text()
            fields = text[text.rfind(")") + 2 :].split()
            if fields[0] == "Z":
                return None
            return {
                "boot": (proc / "sys/kernel/random/boot_id").read_text().strip(),
                "start": fields[19],
                "uid": (proc / str(pid)).stat().st_uid,
                "command": (proc / str(pid) / "cmdline").read_bytes().hex(),
            }
        except (FileNotFoundError, ProcessLookupError):
            return None
    result = subprocess.run(
        ["ps", "-p", str(pid), "-o", "lstart=", "-o", "uid=", "-o", "command="],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        timeout=2,
        check=False,
    )
    if result.returncode == 1 and not result.stdout.strip():
        return None
    if result.returncode or not result.stdout.strip():
        raise OSError("cannot establish node controller process identity")
    return {"ps": result.stdout.decode().strip()}


@contextmanager
def _private_lock(path: Path):
    fd = os.open(path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        info = os.fstat(fd)
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_nlink != 1
            or info.st_uid != os.geteuid()
        ):
            raise ValueError("launcher lock must be an owned regular file")
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield fd
    finally:
        os.close(fd)


def _launch_controller(command: list[str], log: Path, launcher_fd: int):
    # A private inherited launcher lock bridges Popen to Controller's durable
    # source lock. The child drops it on READY=1, after Controller enrollment.
    fd = os.open(log, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    try:
        return subprocess.Popen(
            command,
            stdin=subprocess.DEVNULL,
            stdout=fd,
            stderr=fd,
            start_new_session=True,
            pass_fds=(launcher_fd,),
            close_fds=True,
        )
    finally:
        os.close(fd)


def _owned_status(record: dict, status_dir: Path) -> dict | None:
    try:
        status = read_json(status_dir / "status.json", max_bytes=_MAX_REPLY_BYTES)
    except FileNotFoundError:
        return None
    controller = status.get("controller", {})
    observed = status.get("observed_at_unix")
    if (
        controller.get("pid") != record["pid"]
        or type(observed) not in (int, float)
        or not math.isfinite(observed)
        or observed < record["started_at_unix"]
    ):
        return None
    return status


def _queue_recovery_pending(plan: dict) -> bool:
    """Only a fresh authenticated central view can reopen a stopped queue node."""
    from robotactile.coordinator import QueueLedger

    queue = None
    try:
        token_path = Path(plan["token_file"])
        info = token_path.lstat()
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_uid != os.geteuid()
            or info.st_mode & 0o077
        ):
            raise ValueError("node coordinator token must be private")
        queue = QueueLedger(
            plan["coordinator_url"],
            plan["node_id"],
            token=token_path.read_text().strip(),
            expected_sha256=plan["queue_sha256"],
        )
        completion = queue.completion()
        pending = completion.get("recovery_pending_groups")
        return (
            completion.get("terminal") is False
            and type(pending) is int
            and pending > 0
        )
    except (OSError, ValueError, KeyError, TypeError) as error:
        # Unknown is neither permission to launch nor proof the old terminal
        # report is still current. The fleet retains its bounded SSH backoff.
        raise ConnectionError("queue recovery view unavailable") from error
    finally:
        if queue is not None:
            queue.close()


def _node_status(
    args, record: dict, status_dir: Path, *, plan: dict | None = None
) -> dict | None:
    status = _owned_status(record, status_dir)
    if status is None:
        return None
    controller = status.get("controller", {})
    observed = status["observed_at_unix"]
    # A complete stopped snapshot is durable unless the same queue has newly
    # authorized recovery. Active snapshots also require a fresh live identity.
    stopped_result = terminal_ready(status) or (any(
        row.get("state") == "controller_error"
        for row in status.get("lanes", {}).values()
    ) and not _recoverable_controller_error(status))
    if controller.get("state") == "stopped" and stopped_result:
        if (
            terminal_ready(status)
            and plan is not None
            and plan.get("schema") == QUEUE_NODE_SCHEMA
            and _queue_recovery_pending(plan)
        ):
            return None
        return status
    current = _process_identity(record["pid"])
    if (
        current is None
        or current != record["process_identity"]
        or controller.get("state") != "running"
        or time.time() - observed > 30
        or observed > time.time() + 5
    ):
        return None
    return status


class _ControllerNotReady(Exception):
    """A verified live owner is waiting, without claiming a lock conflict."""


def observe_node(args, *, wait_s: float = 2) -> dict:
    """Ensure one independent finite controller, then read its bounded status."""
    plan = read_json(args.node_plan)
    if content_hash(plan) != args.plan_sha256:
        raise ValueError("node plan differs from the dispatched identity")
    require_sha256(args.plan_sha256)
    if (args.runtime is None) != (args.runtime_sha256 is None):
        raise ValueError("runtime and runtime_sha256 must be supplied together")
    if args.runtime is not None:
        load_runtimes(args.runtime, expected_sha256=args.runtime_sha256)
    from robotactile.control_state import _private

    source = args.control_dir or Path(plan["controller_state"])
    status_dir = args.control_dir or source
    _private(source, create=True)
    launch_dir = source / ".fleet-launcher"
    _private(launch_dir, create=True)
    record_path = launch_dir / "controller.json"
    descriptor = {
        "plan_sha256": args.plan_sha256,
        "plan_path": str(args.node_plan),
        "runtime": str(args.runtime) if args.runtime else None,
        "runtime_sha256": args.runtime_sha256,
        "control_dir": str(args.control_dir) if args.control_dir else None,
    }
    deadline = time.monotonic() + wait_s
    launched_here = False
    reason = "node controller status is not yet fresh"
    while True:
        record = read_json(record_path) if record_path.exists() else None
        if record is not None:
            if record["descriptor"] != descriptor:
                raise ValueError(
                    "existing launcher identity differs from original node plan/runtime"
                )
            try:
                status = _node_status(args, record, status_dir, plan=plan)
            except ConnectionError as error:
                return {"state": "unknown", "reason": str(error)}
            if status is not None:
                return status
        lock_reason = "existing launcher owns the node launcher lock"
        try:
            with _private_lock(launch_dir / "launcher.lock") as launcher_fd:
                record = read_json(record_path) if record_path.exists() else None
                if record is not None and record["descriptor"] != descriptor:
                    raise ValueError("launcher identity changed")
                current = _process_identity(record["pid"]) if record else None
                if current is None and launched_here:
                    return {
                        "state": "unknown",
                        "reason": "node controller exited before fresh status; retained launcher log",
                    }
                if current is not None:
                    if current != record["process_identity"]:
                        reason = (
                            "recorded PID identity changed; controller state is unknown"
                        )
                    # Even an identity mismatch never authorizes process killing
                    # or adoption. Source locking below remains the final gate.
                    else:
                        reason = "existing node controller has no fresh status"
                    if current == record["process_identity"]:
                        raise _ControllerNotReady(reason)
                lock_reason = "existing controller owns the node source lock"
                with _private_lock(source / "controller.lock"):
                    # An unknown owner of the original lock is never duplicated.
                    token = uuid.uuid4().hex
                    command = [
                        sys.executable,
                        "-m",
                        "robotactile.fleet",
                        "--node-controller",
                        "--node-plan",
                        str(args.node_plan),
                        "--plan-sha256",
                        args.plan_sha256,
                        "--launch-token",
                        token,
                        "--launcher-fd",
                        str(launcher_fd),
                    ]
                    if args.runtime is not None:
                        command += [
                            "--runtime",
                            str(args.runtime),
                            "--runtime-sha256",
                            args.runtime_sha256,
                        ]
                    if args.control_dir is not None:
                        command += ["--control-dir", str(args.control_dir)]
                    # Release the probe source lock before the child takes its
                    # own Controller lock; the inherited launcher lock bridges it.
                started = time.time()
                process = _launch_controller(
                    command, launch_dir / f"{token}.log", launcher_fd
                )
                launched_here = True
                record = {
                    "descriptor": descriptor,
                    "pid": process.pid,
                    "process_identity": _process_identity(process.pid),
                    "started_at_unix": started,
                    "launch_token": token,
                }
                # Each failed or interrupted launch retains its own immutable
                # identity and log; the current pointer only selects recovery.
                write_json(launch_dir / f"{token}.json", record)
                write_json(record_path, record, replace=True)
        except _ControllerNotReady:
            pass
        except BlockingIOError:
            reason = lock_reason
        if time.monotonic() >= deadline:
            if (
                record is not None
                and record.get("process_identity") is not None
                and _process_identity(record["pid"]) == record["process_identity"]
            ):
                if _owned_status(record, status_dir) is not None:
                    return {
                        "state": "unknown",
                        "reason": reason,
                        "owner_alive": {
                            "pid": record["pid"],
                            "started_at_unix": record["started_at_unix"],
                            "process_identity": record["process_identity"],
                        },
                    }
                return {
                    "state": "starting",
                    "reason": reason + "; verified controller has not published its first status",
                    "pid": record["pid"],
                    "started_at_unix": record["started_at_unix"],
                }
            return {"state": "unknown", "reason": reason}
        time.sleep(min(0.05, max(0, deadline - time.monotonic())))


def _run_node_controller(args) -> None:
    """The child owns the unchanged plan until its finite batch terminates."""
    from robotactile import controller

    fd = args.launcher_fd
    original = controller._notify

    def notify(message):
        nonlocal fd
        if message == "READY=1" and fd is not None:
            os.close(fd)
            fd = None
        original(message)

    controller._notify = notify
    try:
        controller.run_config(
            args.node_plan,
            runtime_path=args.runtime,
            expected_plan_sha256=args.plan_sha256,
            expected_runtime_sha256=args.runtime_sha256,
            control_dir=args.control_dir,
        )
    finally:
        controller._notify = original
        if fd is not None:
            os.close(fd)


def _node_main() -> None:
    """SSH endpoint starts/reuses the finite authority and reads status only."""

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--node-plan", type=Path, required=True)
    parser.add_argument("--plan-sha256", required=True)
    parser.add_argument("--runtime", type=Path)
    parser.add_argument("--runtime-sha256")
    parser.add_argument("--control-dir", type=Path)
    parser.add_argument(
        "--node-controller", action="store_true", help=argparse.SUPPRESS
    )
    parser.add_argument("--launch-token", help=argparse.SUPPRESS)
    parser.add_argument("--launcher-fd", type=int, help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.node_controller:
        _run_node_controller(args)
        return
    state = observe_node(args)
    print(
        json.dumps(
            {"schema": REPLY_SCHEMA, "plan_sha256": args.plan_sha256, "state": state},
            separators=(",", ":"),
        )
    )


if __name__ == "__main__":
    _node_main()
