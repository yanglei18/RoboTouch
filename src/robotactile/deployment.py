"""Declared file deployment over SSH; execution remains in ``supervise``.

The receiver uses only the standard library and also runs as a standalone file
on a node where this package has not yet been installed. No campaign imports,
runtime installation, ownership changes or model launches are performed.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import io
import json
import os
import shlex
import stat
import subprocess
import tarfile
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager, suppress
from pathlib import Path, PurePosixPath
from typing import Callable

SCHEMA = "robotactile.fleet-deployment.v1"
_MAX_PAYLOAD = 64 * 1024 * 1024
_MAX_UNPACKED = 256 * 1024 * 1024


def _digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _destination(value: str) -> Path:
    if not isinstance(value, str) or "\0" in value:
        raise ValueError("deployment destination must be an absolute path")
    path = Path(value)
    if not path.is_absolute() or path == Path("/") or ".." in path.parts:
        raise ValueError("deployment destination must be an explicit non-root path")
    return path


def _directory(path: Path) -> None:
    """Do not follow symlinks when creating a declared installation directory."""
    for parent in reversed((path, *path.parents)):
        if parent.is_symlink():
            raise ValueError(f"symlink deployment directory: {parent}")
        parent.mkdir(mode=0o755, exist_ok=True)
        if not parent.is_dir():
            raise ValueError(f"not a deployment directory: {parent}")


def _install_file(path: Path, data: bytes, mode: int) -> str:
    _directory(path.parent)
    if path.is_symlink():
        raise ValueError(f"symlink deployment target: {path}")
    if path.exists():
        if not path.is_file() or path.read_bytes() != data:
            raise ValueError(f"existing deployment differs; use a new path: {path}")
        if stat.S_IMODE(path.stat().st_mode) != mode:
            raise ValueError(f"existing deployment mode differs: {path}")
        return "retained"
    fd, temporary = tempfile.mkstemp(prefix=".robotactile-file-", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
            os.fchmod(stream.fileno(), mode)
        try:
            os.link(temporary, path)  # No overwrite, also after a concurrent install.
        except FileExistsError:
            return _install_file(path, data, mode)
        return "installed"
    finally:
        os.unlink(temporary)


def _archive_files(data: bytes) -> dict[str, tuple[bytes, int]]:
    files, total = {}, 0
    with tarfile.open(fileobj=io.BytesIO(data)) as archive:
        for member in archive:
            name = PurePosixPath(member.name)
            if name.is_absolute() or ".." in name.parts or not name.parts:
                raise ValueError("unsafe deployment archive path")
            if member.isdir():
                continue
            if not member.isfile() or str(name) in files:
                raise ValueError(
                    "archive needs unique regular files; links are unsupported"
                )
            total += member.size
            if total > _MAX_UNPACKED or len(files) >= 20_000:
                raise ValueError("deployment archive exceeds source-package budget")
            stream = archive.extractfile(member)
            if stream is None:
                raise ValueError("unreadable deployment archive member")
            # Private declarations (e.g. node tokens) must not become public.
            mode = (
                0o600
                if stat.S_IMODE(member.mode) == 0o600
                else (0o755 if member.mode & 0o111 else 0o644)
            )
            files[str(name)] = (stream.read(), mode)
    if not files:
        raise ValueError("empty deployment archive")
    return files


def _source_bytes(path: Path) -> bytes:
    """Read a pinned regular file on the receiving node without following links."""
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode):
            raise ValueError("remote_source must be a regular non-symlink file")
        if info.st_size > _MAX_PAYLOAD:
            raise ValueError("remote_source exceeds source-package budget")
        data = stream.read(_MAX_PAYLOAD + 1)
        if len(data) > _MAX_PAYLOAD:
            raise ValueError("remote_source exceeds source-package budget")
        return data


def _prepare_items(payload: dict, *, read_sources: bool = True) -> list:
    """The sender and standalone receiver use the same byte/path validation."""
    if payload.get("schema") != SCHEMA:
        raise ValueError("unknown deployment payload schema")
    prepared, destinations, roots = [], set(), set()
    total = 0
    for item in payload["items"]:
        path = _destination(item["remote"])
        if path in roots:
            raise ValueError("duplicate deployment destination")
        roots.add(path)
        if item["kind"] not in {"file", "archive"}:
            raise ValueError("unknown deployment item kind")
        if ("data" in item) == ("remote_source" in item):
            raise ValueError("deployment item needs exactly one byte source")
        pin = item["sha256"]
        if (
            not isinstance(pin, str)
            or len(pin) != 64
            or any(c not in "0123456789abcdef" for c in pin)
        ):
            raise ValueError("deployment source needs a lowercase SHA256")
        if "remote_source" in item:
            if item["kind"] != "file":
                raise ValueError("remote_source supports files only")
            source = _destination(item["remote_source"])
            data = _source_bytes(source) if read_sources else None
        else:
            data = base64.b64decode(item["data"], validate=True)
        if data is not None and _digest(data) != pin:
            raise ValueError("deployment payload digest mismatch")
        if data is not None and "document_sha256" in item:
            canonical = json.dumps(
                json.loads(data), sort_keys=True, separators=(",", ":"), allow_nan=False
            ).encode()
            if _digest(canonical) != item["document_sha256"]:
                raise ValueError("deployed runtime differs from fleet pin")
        try:
            files = _archive_files(data) if item["kind"] == "archive" else None
        except tarfile.TarError as exc:
            raise ValueError("invalid deployment source archive") from exc
        total += (
            sum(len(content) for content, _ in files.values())
            if files
            else len(data or b"")
        )
        if total > _MAX_UNPACKED:
            raise ValueError("deployment exceeds source-package budget")
        mode = item.get("mode", 0o600)
        if type(mode) is not int or mode not in {0o600, 0o644, 0o755}:
            raise ValueError("deployment mode must be 0600, 0644 or 0755")
        targets = {path / name for name in files} if files else {path}
        if destinations & targets:
            raise ValueError("overlapping deployment targets")
        destinations.update(targets)
        prepared.append((item, path, data, files, mode))
    if not prepared:
        raise ValueError("empty deployment payload")
    if any(destinations.intersection(path.parents) for path in destinations):
        raise ValueError("deployment file conflicts with a parent directory")
    return prepared


def receive(payload: dict) -> dict:
    """Install explicit bytes idempotently; never overwrite an existing file."""
    prepared = _prepare_items(payload)  # No target writes until all bytes validate.
    receipts = []
    for item, path, data, files, mode in prepared:
        states = (
            [
                _install_file(path / name, content, permissions)
                for name, (content, permissions) in files.items()
            ]
            if files
            else [_install_file(path, data, mode)]
        )
        receipts.append(
            {
                "remote": str(path),
                "sha256": item["sha256"],
                "state": "retained"
                if all(s == "retained" for s in states)
                else "installed",
            }
        )
    return {
        "schema": SCHEMA,
        "node_id": payload["node_id"],
        "files": receipts,
        "launches_performed": 0,
    }


def _item(local: Path | None, raw: dict, *, kind: str) -> dict:
    if set(raw) - {"local", "remote_source", "remote", "sha256", "mode"}:
        raise ValueError("unsupported deployment file fields")
    if ("local" in raw) == ("remote_source" in raw):
        raise ValueError("file needs exactly one of local or remote_source")
    if "remote_source" in raw:
        if kind != "file":
            raise ValueError("remote_source supports files only")
        return {
            "kind": kind,
            "remote": raw["remote"],
            "sha256": raw["sha256"],
            "remote_source": str(_destination(raw["remote_source"])),
            "mode": raw.get("mode", 0o600),
        }
    if local.stat().st_size > _MAX_PAYLOAD:
        raise ValueError("declared file exceeds source-package budget")
    data = local.read_bytes()
    if _digest(data) != raw["sha256"]:
        raise ValueError(f"declared source digest mismatch: {local}")
    return {
        "kind": kind,
        "remote": raw["remote"],
        "sha256": raw["sha256"],
        "data": base64.b64encode(data).decode(),
        "mode": raw.get("mode", 0o600),
    }


def prepare_deployment(path: Path) -> tuple[dict, list[tuple[dict, dict]]]:
    """Resolve one declaration, preserving embedded plans and pinned runtimes."""
    from robotactile.artifacts import read_json, read_queue_document
    from robotactile.fleet import validate_fleet
    from robotactile.protocol import content_hash

    path = Path(path).resolve()
    config = read_json(path)
    if set(config) != {"schema", "fleet", "nodes"} or config["schema"] != SCHEMA:
        raise ValueError("fleet-deployment needs schema/fleet/nodes")
    fleet = read_queue_document(path.parent / config["fleet"])
    validate_fleet(fleet)
    if set(config["nodes"]) != {n["plan"]["node_id"] for n in fleet["nodes"]}:
        raise ValueError("deployment must name exactly the declared fleet nodes")
    prepared = []
    for node in fleet["nodes"]:
        name = node["plan"]["node_id"]
        files = config["nodes"][name]
        if not isinstance(files, dict) or files.keys() - {"files", "archives"}:
            raise ValueError("node deployment supports files/archives only")
        data = json.dumps(node["plan"], sort_keys=True).encode()
        items = [
            {
                "kind": "file",
                "remote": node["plan_path"],
                "sha256": _digest(data),
                "data": base64.b64encode(data).decode(),
                "mode": 0o600,
            }
        ]
        for field, kind in (("files", "file"), ("archives", "archive")):
            for raw in files.get(field, []):
                item = _item(
                    path.parent / raw["local"] if "local" in raw else None,
                    raw,
                    kind=kind,
                )
                if kind == "file" and raw["remote"] == node.get("runtime_path"):
                    if "remote_source" in item:
                        item["document_sha256"] = node["runtime_sha256"]
                    else:
                        runtime = json.loads(base64.b64decode(item["data"]))
                        if content_hash(runtime) != node["runtime_sha256"]:
                            raise ValueError("deployed runtime differs from fleet pin")
                items.append(item)
        payload = {"schema": SCHEMA, "node_id": name, "items": items}
        if len(json.dumps(payload).encode()) > _MAX_PAYLOAD:
            raise ValueError("deployment payload exceeds source-package budget")
        _prepare_items(
            payload, read_sources=False
        )  # Never read node-local sources here.
        prepared.append((node, payload))
    return fleet, prepared


@contextmanager
def _transfer_connection(ssh: list[str], host: str, deadline: float, timeout_s: float):
    """Own a foreground master and its private, short Unix socket."""
    with (
        tempfile.TemporaryDirectory(prefix="rbt-deploy-", dir="/tmp") as root,
        tempfile.TemporaryFile() as errors,
    ):
        socket = Path(root) / "control"
        process = subprocess.Popen(
            [
                *ssh,
                "-M",
                "-N",
                "-S",
                str(socket),
                "-o",
                "ControlPersist=no",
                "-o",
                "ForkAfterAuthentication=no",
                host,
            ],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=errors,
        )
        try:
            while not socket.exists():
                code = process.poll()
                if code is not None:
                    errors.seek(0)
                    raise ConnectionError(
                        "deployment SSH master exited: "
                        + errors.read(8192).decode(errors="replace")
                    )
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise subprocess.TimeoutExpired(
                        "deployment SSH readiness", timeout_s
                    )
                time.sleep(min(0.05, remaining))
            yield socket, process
        finally:
            if process.poll() is None:
                process.terminate()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=5)


def transfer_node(node: dict, payload: dict, timeout_s: float) -> dict:
    """File transport has a real EOF, unlike JSON piped into an SSH subprocess."""
    from robotactile.fleet import _ssh_options

    ssh = _ssh_options(node)
    host = node["ssh"]["host"]
    user = node["ssh"].get("user")
    endpoint = f"{user}@{host}" if user else host
    if ":" in host:
        endpoint = f"{user + '@' if user else ''}[{host}]"
    scp = [
        "scp",
        "-O",
        "-P",
        str(node["ssh"]["port"]),
        "-o",
        "BatchMode=yes",
        "-o",
        "ConnectTimeout=90",
    ]
    if "identity_file" in node["ssh"]:
        scp += ["-i", node["ssh"]["identity_file"]]
    deadline = time.monotonic() + timeout_s
    with (
        tempfile.TemporaryDirectory(prefix="robotactile-deploy-") as local,
        _transfer_connection(ssh, host, deadline, timeout_s) as (socket, master),
    ):
        # Never fall back to a new handshake if the owned master disappears.
        # The master owns ProxyJump; multiplexed clients must not let -J
        # override ProxyCommand=false when their socket is unavailable.
        ssh = _ssh_options(
            {
                **node,
                "ssh": {
                    key: value
                    for key, value in node["ssh"].items()
                    if key != "proxy_jump"
                },
            }
        )
        control = [
            "-o",
            "ControlMaster=no",
            "-o",
            "ControlPersist=no",
            "-o",
            "ProxyCommand=false",
        ]
        ssh += ["-S", str(socket), *control]
        scp += ["-o", f"ControlPath={socket}", *control]

        def remaining_budget() -> float:
            if master.poll() is not None or not socket.exists():
                raise ConnectionError("deployment SSH master is no longer available")
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise subprocess.TimeoutExpired("deployment transfer", timeout_s)
            return remaining

        document = Path(local) / "payload.json"
        document.write_text(json.dumps(payload))
        document.chmod(0o600)
        stage = subprocess.run(
            [*ssh, host, "mktemp -d /tmp/robotactile-deploy.XXXXXXXX"],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=remaining_budget(),
            check=True,
        ).stdout.strip()
        if not stage.startswith("/tmp/robotactile-deploy.") or "/" in stage[5:]:
            raise ValueError("unexpected remote transfer directory")
        remote_payload, receiver = stage + "/payload.json", stage + "/receive.py"
        try:
            for source, target in (
                (document, remote_payload),
                (Path(__file__), receiver),
            ):
                subprocess.run(
                    [*scp, str(source), endpoint + ":" + shlex.quote(target)],
                    stdin=subprocess.DEVNULL,
                    capture_output=True,
                    timeout=remaining_budget(),
                    check=True,
                )
            result = subprocess.run(
                [
                    *ssh,
                    host,
                    shlex.join([node["python"], receiver, "--receive", remote_payload]),
                ],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                timeout=remaining_budget(),
                check=True,
            )
            return json.loads(result.stdout)
        finally:
            # Remove only three known disposable transfer paths, never a tree.
            cleanup = shlex.join(["rm", "-f", "--", remote_payload, receiver])
            cleanup += " && " + shlex.join(["rmdir", "--", stage])
            # Transport loss is not permission to change target files.
            with suppress(OSError, subprocess.TimeoutExpired):
                subprocess.run(
                    [*ssh, host, cleanup],
                    stdin=subprocess.DEVNULL,
                    capture_output=True,
                    timeout=10,
                    check=False,
                )


def deploy_fleet(path: Path, *, transfer: Callable | None = None) -> dict:
    fleet, prepared = prepare_deployment(path)
    send = transfer or transfer_node

    def deploy(pair):
        node, payload = pair
        name = payload["node_id"]
        try:
            receipt = send(node, payload, fleet["command_timeout_s"])
            expected = {(i["remote"], i["sha256"]) for i in payload["items"]}
            if (
                receipt.get("schema") != SCHEMA
                or receipt.get("node_id") != name
                or receipt.get("launches_performed") != 0
                or len(receipt["files"]) != len(expected)
                or any(
                    r["state"] not in {"installed", "retained"}
                    for r in receipt["files"]
                )
                or {(r["remote"], r["sha256"]) for r in receipt["files"]} != expected
            ):
                raise ValueError("deployment receipt differs from declared files")
            return name, {"status": "deployed", "receipt": receipt}
        except (
            OSError,
            ValueError,
            KeyError,
            TypeError,
            subprocess.SubprocessError,
        ) as exc:
            return name, {"status": "unknown", "reason": type(exc).__name__}

    with ThreadPoolExecutor(max_workers=len(prepared)) as pool:
        rows = dict(pool.map(deploy, prepared))
    return {
        "schema": SCHEMA,
        "nodes": rows,
        "successful": all(r["status"] == "deployed" for r in rows.values()),
        "launches_performed": 0,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--receive", type=Path, required=True)
    args = parser.parse_args()
    if args.receive.stat().st_size > _MAX_PAYLOAD:
        parser.error("oversized deployment payload")
    print(json.dumps(receive(json.loads(args.receive.read_bytes()))))
