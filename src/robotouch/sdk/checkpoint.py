"""Opt-in, single-writer checkpoints for an in-process local run."""

from __future__ import annotations

import hashlib
import json
import os
from contextlib import contextmanager
from pathlib import Path

from robotouch import api

FATAL = {"execution_error", "cleanup_error"}


def _source_hash() -> str:
    root = Path(__file__).resolve().parents[1]
    return api.canonical_hash({
        path.relative_to(root).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in root.rglob("*.py")
    })


def _write(stream, data: dict, previous: str) -> str:
    digest = api.canonical_hash([previous, data])
    record = json.dumps({**data, "sha256": digest}, allow_nan=False)
    stream.write((record + "\n").encode())
    stream.flush()
    os.fsync(stream.fileno())
    return digest


def _read(line: bytes, previous: str) -> tuple[dict, str]:
    if not line.endswith(b"\n"):
        raise ValueError("Missing or incomplete progress record")
    data = json.loads(line)
    if not isinstance(data, dict):
        raise ValueError("Invalid progress record")
    digest = data.pop("sha256", None)
    if digest != api.canonical_hash([previous, data]):
        raise ValueError("Corrupt or reordered progress record")
    return data, digest


def _restore(stream, header, schedule, config, rows):
    saved, digest = _read(stream.readline(), "")
    if saved != header:
        raise ValueError("Resume requires identical run_id, code, version and task plans")
    for line in stream:
        record, digest = _read(line, digest)
        row = record["row"]
        if len(rows) >= len(schedule) or row.get("status") in FATAL:
            raise ValueError("Unexpected or fatal progress record")
        plan, seed, label = schedule[len(rows)]
        if (row["task"], row["seed"], row["condition"]) != (plan.task, seed, label):
            raise ValueError("Progress differs from the scheduled order")
        spec = config["tasks"][plan.task]
        if row["status"] != "skipped":
            policy = spec.setdefault("policy", record["policy"])
            identity = api.PolicyIdentity(**policy)
            backend = {key: row[key] for key in ("backend_id", "success_predicate_id")}
            if not config["model"]:
                config["model"] = identity.system_id
            if (
                row["model"] != config["model"] or identity.system_id != row["model"]
                or identity.action_spec != plan.action_spec or policy != record["policy"]
                or row["policy_sha256"] != identity.sha256
                or spec.setdefault("backend", backend) != backend
            ):
                raise ValueError("Inconsistent adapter identities in progress")
        rows.append(row)
    return digest


@contextmanager
def checkpoint(directory, plans, schedule, config, rows, *, run_id, resume):
    if run_id is None and not resume:
        directory.mkdir(parents=True, exist_ok=False)
        yield None
        return
    if not isinstance(run_id, str) or not run_id.strip():
        raise ValueError("Supply a nonempty run_id from the first call to enable resume")
    if config["mode"] not in {"custom", "synthetic", "frozen_local"}:
        raise ValueError("Checkpoints are for local SDK runs only")
    import fcntl

    config.update(run_id=run_id, source_sha256=_source_hash())
    header = {
        "schema": "robotouch.local.v1",
        "config": json.loads(json.dumps(config)),
        "tasks": [[p.task, p.min_observations, sorted(p.terminals)] for p in plans],
    }
    if not resume:
        directory.mkdir(parents=True, exist_ok=False)
    path = directory / "progress.jsonl"
    if directory.is_symlink() or path.is_symlink():
        raise ValueError("Expected a local checkpoint directory without symlinks")
    with path.open("r+b" if resume else "x+b") as stream:
        fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if list(directory.iterdir()) != [path] or os.fstat(stream.fileno()).st_nlink != 1:
            raise FileExistsError("Expected only an unfinished local progress.jsonl")
        if resume:
            digest = _restore(stream, header, schedule, config, rows)
        else:
            digest = _write(stream, header, "")

        def append(row):
            nonlocal digest
            policy = config["tasks"][row["task"]].get("policy")
            digest = _write(stream, {"row": row, "policy": policy}, digest)

        yield append
