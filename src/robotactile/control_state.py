"""Place control metadata locally without changing the immutable experiment plan.

The original controller lock remains held for the whole local execution. This
is a single-host migration, not automatic failover from a shared-disk replica.
"""

from __future__ import annotations

import fcntl
import hashlib
import os
import sqlite3
import stat
import tempfile
from contextlib import ExitStack, closing, contextmanager
from pathlib import Path
from typing import Iterator

from robotactile.artifacts import read_json, write_json

MARKER = "control-migration.json"


def _private(path: Path, *, create: bool = False) -> None:
    if create:
        path.mkdir(mode=0o700, parents=True, exist_ok=True)
    info = path.lstat()
    if (
        not stat.S_ISDIR(info.st_mode)
        or info.st_uid != os.geteuid()
        or stat.S_IMODE(info.st_mode) & 0o077
    ):
        raise ValueError("control state must be an owned private directory")


def _regular(path: Path) -> None:
    info = path.lstat()
    if (
        not stat.S_ISREG(info.st_mode)
        or info.st_uid != os.geteuid()
        or info.st_nlink != 1
    ):
        raise ValueError("control metadata must be an owned regular file")


@contextmanager
def _lock(path: Path) -> Iterator[None]:
    fd = os.open(path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        _regular(path)
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield
    finally:
        os.close(fd)


def _sync(path: Path) -> None:
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _database(path: Path) -> None:
    """Reject an empty or incomplete copy without ever initializing its schema."""
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        tables = {
            row[0]
            for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")
        }
    if not {"protocols", "attempts", "accepted", "events"} <= tables:
        raise ValueError("incomplete control ledger schema")


def _files_present(path: Path) -> bool:
    present = [os.path.lexists(path / name) for name in ("plan.json", "ledger.sqlite")]
    if any(present) and not all(present):
        raise ValueError("incomplete control state: plan and ledger must coexist")
    return all(present)


def _verify_target(target: Path, identity: dict) -> None:
    """Seal fresh initialization, or verify the previously sealed local plan."""
    if not _files_present(target):
        if identity["plan_sha256"] is None and not (
            set(target.iterdir()) - {target / "controller.lock", target / MARKER}
        ):
            return
        raise ValueError("incomplete initialized control target")
    for name in ("plan.json", "ledger.sqlite"):
        _regular(target / name)
    digest = hashlib.sha256((target / "plan.json").read_bytes()).hexdigest()
    if identity["plan_sha256"] not in (None, digest):
        raise ValueError("local immutable plan differs from migration identity")
    _database(target / "ledger.sqlite")
    if identity["plan_sha256"] is None:
        write_json(target / MARKER, {**identity, "plan_sha256": digest}, replace=True)


def _initialize(source: Path, target: Path) -> None:
    """Migrate existing metadata or enroll a fresh local-only initialization."""
    plan = None
    if _files_present(source):
        for name in ("plan.json", "ledger.sqlite"):
            _regular(source / name)
        plan = (source / "plan.json").read_bytes()
    identity = {
        "schema": "robotactile.control-migration.v1",
        "source": str(source),
        "target": str(target),
        "plan_sha256": hashlib.sha256(plan).hexdigest() if plan is not None else None,
    }
    marker = target / MARKER
    if marker.exists() or marker.is_symlink():
        saved = read_json(marker)
        if (
            set(saved) != set(identity)
            or any(
                saved[key] != identity[key] for key in ("schema", "source", "target")
            )
            or (plan is not None and saved["plan_sha256"] != identity["plan_sha256"])
        ):
            raise ValueError(
                "control migration source, target or immutable plan differs"
            )
        _verify_target(target, saved)
        return
    if set(target.iterdir()) - {target / "controller.lock"}:
        raise ValueError(
            "target has legacy or incomplete control state without a marker"
        )
    if plan is None:
        write_json(marker, identity)
        return
    stage = Path(tempfile.mkdtemp(prefix=".control-migration-", dir=target))
    # Failed staging is retained as evidence and blocks an implicit overwrite.
    staged_plan = stage / "plan.json"
    fd = os.open(staged_plan, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "wb") as stream:
        stream.write(plan)
        stream.flush()
        os.fsync(stream.fileno())
    staged_db = stage / "ledger.sqlite"
    fd = os.open(staged_db, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    os.close(fd)
    with (
        closing(
            sqlite3.connect((source / "ledger.sqlite").as_uri() + "?mode=ro", uri=True)
        ) as original,
        closing(sqlite3.connect(staged_db)) as copied,
    ):
        original.backup(copied)
        copied.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        _database(staged_db)
    _sync(staged_db)
    for name in ("plan.json", "ledger.sqlite"):
        os.link(stage / name, target / name, follow_symlinks=False)
        (stage / name).unlink()
    stage.rmdir()
    _sync(target)
    write_json(marker, identity)


@contextmanager
def control_state(source: Path, target: Path | None) -> Iterator[Path]:
    """Hold the original controller lease while running from an optional local copy.

    BatchController owns the target controller.lock after initialization. The
    source files are retained; an initialized target is never copied over again.
    Fresh batches create their plan and ledger directly in the target. Close
    BatchController before leaving this context so its fresh plan can be sealed.
    """
    if target is None:
        yield source
        return
    source, target = Path(source), Path(target)
    _private(source, create=True)
    _private(target, create=True)
    source, target = source.resolve(), target.resolve()
    if source == target:
        yield source
        return
    with _lock(source / "controller.lock"):
        with _lock(target / "controller.lock"):
            _initialize(source, target)
        yield target
        with _lock(target / "controller.lock"):
            _verify_target(target, read_json(target / MARKER))


@contextmanager
def queue_handoff(plan: dict, node_id: str):
    """Hold retired writer locks and check only the groups being handed over.

    No old plan/DB is modified. Unresolved/accepted groups cannot be moved to
    another idle GPU. Failed groups need the declared same-protocol recovery
    and verified original cleanup, checked against live local source ledgers.
    """
    from robotactile.batch_records import read_batch_source
    from robotactile.protocol import GroupKey, content_hash
    from robotactile.results import CleanupReceipt, ExecutionBinding

    node = plan["nodes"][node_id]
    sources = node.get("handoff_sources", [])
    locks = {Path(s["ledger"]).parent for s in sources} | {
        Path(s["controller_state"]) for s in sources
    }
    if Path(node["controller_state"]) in locks:
        raise ValueError(
            "new queue control state must not overwrite a retired controller"
        )
    groups = {GroupKey(**r["key"]): r for r in plan["groups"]}
    with ExitStack() as stack:
        for root in sorted(locks):
            _private(root)
            stack.enter_context(_lock(root / "controller.lock"))
        for source in sources:
            view = read_batch_source(Path(source["plan"]), Path(source["ledger"]))
            if view["source"]["plan_sha256"] != source["plan_sha256"]:
                raise ValueError("retired source plan identity changed")
            latest = {}
            for attempt in view["attempts"]:
                key = ExecutionBinding.from_dict(attempt["binding"]).key
                if key not in groups:
                    continue
                if attempt["accepted"] or attempt["state"] in {
                    "running",
                    "fenced",
                    "finalizing",
                }:
                    raise ValueError(
                        "accepted or unresolved old group cannot be handed over"
                    )
                latest[key] = attempt
            for key, attempt in latest.items():
                recovery = groups[key].get("recovery")
                receipt = (
                    CleanupReceipt.from_dict(attempt["receipt"])
                    if attempt["receipt"]
                    else None
                )
                if (
                    not recovery
                    or recovery["previous_attempt_id"] != attempt["id"]
                    or receipt is None
                    or not receipt.verified
                ):
                    raise ValueError(
                        "failed group needs its declared repaired attempt and original cleanup"
                    )
        yield {"queue_sha256": content_hash(plan), "sources": sources}
