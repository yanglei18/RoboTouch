"""Controller-owned POSIX snapshots; not a sandbox against malicious same-UID code.

Only trusted cleanup observations authorize source reads. A validator is supplied
by the controller, never selected by worker metadata. Failed snapshots are kept.
"""

from __future__ import annotations

import fcntl
import hashlib
import json
import math
import os
import stat
import tempfile
from contextlib import contextmanager, suppress
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Callable

from robotactile.protocol import (
    FrozenProtocol,
    canonical_json,
    content_hash,
    require_sha256,
)
from robotactile.results import (
    CleanupReceipt,
    ConditionResult,
    ExecutionBinding,
    Failure,
)


@dataclass(frozen=True)
class Validation:
    results: tuple[ConditionResult, ...]
    failure: Failure | None = None


@dataclass(frozen=True)
class PublishedAttempt:
    binding_sha256: str
    package_sha256: str
    path: Path
    validator_sha256: str
    results: tuple[ConditionResult, ...]
    failure: Failure | None
    evidence_tier: str


class CapacityBlocked(RuntimeError):
    """Durable storage admission is full; existing publications remain readable."""


@dataclass(frozen=True)
class StorageBudget:
    max_store_bytes: int
    max_pending_attempts: int
    min_free_bytes: int

    def __post_init__(self) -> None:
        for value in (self.max_store_bytes, self.max_pending_attempts):
            if type(value) is not int or value < 1:
                raise ValueError("positive storage and pending limits required")
        if type(self.min_free_bytes) is not int or self.min_free_bytes < 0:
            raise ValueError("nonnegative minimum free space required")


def _directory(path: Path) -> int:
    """Open each component without following symlinks, including ancestors."""
    if ".." in path.parts:
        raise ValueError("parent traversal is forbidden")
    path = Path(os.path.abspath(path))
    fd = os.open(path.anchor, os.O_RDONLY | os.O_DIRECTORY)
    try:
        for part in path.parts[1:]:
            child = os.open(
                part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd
            )
            os.close(fd)
            fd = child
        return fd
    except BaseException:
        os.close(fd)
        raise


def _regular(fd: int) -> os.stat_result:
    info = os.fstat(fd)
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise ValueError("expected a regular file without hardlinks")
    return info


def _identity(info: os.stat_result) -> tuple:
    # Reads may update atime, which does not indicate a writer or changed bytes.
    return (
        info.st_dev,
        info.st_ino,
        info.st_mode,
        info.st_nlink,
        info.st_size,
        info.st_mtime_ns,
        info.st_ctime_ns,
    )


def _unique(pairs: list[tuple[str, object]]) -> dict:
    result: dict = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON key")
        result[key] = value
    return result


def _json_regular(fd: int) -> os.stat_result:
    info = os.fstat(fd)
    # Atomic replacement unlinks the old inode while a reader still owns its
    # descriptor. Its bytes remain a valid snapshot; multiple links do not.
    if not stat.S_ISREG(info.st_mode) or info.st_nlink not in (0, 1):
        raise ValueError("expected a regular JSON file without hardlinks")
    return info


def _json_unchanged(before: os.stat_result, after: os.stat_result) -> bool:
    fields = ("st_dev", "st_ino", "st_mode", "st_size", "st_mtime_ns")
    if any(getattr(before, field) != getattr(after, field) for field in fields):
        return False
    if before.st_nlink == 1 and after.st_nlink == 0:
        # Unlink changes ctime, but not the size or modification time of data.
        return True
    return before.st_nlink == after.st_nlink and before.st_ctime_ns == after.st_ctime_ns


MAX_QUEUE_DOCUMENT_BYTES = 32 * 1024**2


def read_queue_document(path: Path) -> dict:
    """Read a bounded queue or fleet document using the strict JSON reader."""
    return read_json(path, max_bytes=MAX_QUEUE_DOCUMENT_BYTES)


def read_json(path: Path, max_bytes: int = 1048576) -> dict:
    if type(max_bytes) is not int or max_bytes < 1:
        raise ValueError("positive JSON byte limit required")
    parent = _directory(path.parent)
    try:
        fd = os.open(
            path.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent
        )
    finally:
        os.close(parent)
    with os.fdopen(fd, "rb") as stream:
        before = _json_regular(stream.fileno())
        if before.st_size > max_bytes:
            raise ValueError("JSON byte limit exceeded")
        data = stream.read(max_bytes + 1)
        after = _json_regular(stream.fileno())
        if len(data) > max_bytes or not _json_unchanged(before, after):
            raise ValueError("JSON changed or exceeded byte limit")

    def invalid_constant(value: str) -> None:
        raise ValueError(f"nonfinite JSON value: {value}")

    def finite_float(value: str) -> float:
        number = float(value)
        # Valid JSON number syntax can still overflow Python's float (1e999).
        if not math.isfinite(number):
            raise ValueError(f"nonfinite JSON value: {value}")
        return number

    value = json.loads(
        data,
        object_pairs_hook=_unique,
        parse_constant=invalid_constant,
        parse_float=finite_float,
    )
    if not isinstance(value, dict):
        raise ValueError("JSON object required")
    # The decoder produces only JSON types with string object keys; numeric
    # callbacks reject nonfinite values during parsing. Do not walk, sort and
    # serialize potentially multi-GB observation documents again just to check
    # those same constraints. Integer parsing retains the standard decoder.
    return value


def write_json(path: Path, value: object, *, replace: bool = False) -> None:
    data = (canonical_json(value) + "\n").encode()
    parent = _directory(path.parent)
    temp_name = ".json-" + os.urandom(16).hex()
    try:
        fd = os.open(
            temp_name,
            os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
            0o600,
            dir_fd=parent,
        )
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        if replace:
            try:
                info = os.stat(path.name, dir_fd=parent, follow_symlinks=False)
                if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                    raise ValueError("replacement target must be a regular file")
            except FileNotFoundError:
                pass
            os.replace(temp_name, path.name, src_dir_fd=parent, dst_dir_fd=parent)
        else:
            os.link(
                temp_name,
                path.name,
                src_dir_fd=parent,
                dst_dir_fd=parent,
                follow_symlinks=False,
            )
            os.unlink(temp_name, dir_fd=parent)
        os.fsync(parent)
    finally:
        # A failed write's temporary file is deliberately retained.
        os.close(parent)


def _scan_files(
    source: Path,
    destination: Path | None = None,
    *,
    max_files: int,
    max_bytes: int,
    free_guard: Callable[[int], None] | None = None,
    progress: Callable[[str, int], None] | None = None,
) -> list[dict]:
    """One bounded no-follow scanner for publication, recovery and offline reads."""
    entries: list[dict] = []
    size = 0
    nodes = 0
    phase = "copy" if destination is not None else "hash"
    if progress is not None:
        progress(phase, 0)

    def visit(fd: int, relative: Path, target: Path | None) -> None:
        nonlocal size, nodes
        before_dir = os.fstat(fd)
        for name in sorted(os.listdir(fd)):
            nodes += 1
            if nodes > max_files:
                raise ValueError(
                    "artifact file count limit exceeded (including directories)"
                )
            info = os.stat(name, dir_fd=fd, follow_symlinks=False)
            rel = relative / name
            if stat.S_ISDIR(info.st_mode):
                child = os.open(
                    name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd
                )
                try:
                    if (info.st_dev, info.st_ino) != (
                        os.fstat(child).st_dev,
                        os.fstat(child).st_ino,
                    ):
                        raise ValueError("source directory changed")
                    out = target / name if target else None
                    if out is not None:
                        out.mkdir(mode=0o700)
                    visit(child, rel, out)
                finally:
                    os.close(child)
            else:
                if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                    raise ValueError("symlinks, hardlinks and special files forbidden")
                child = os.open(
                    name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd
                )
                with os.fdopen(child, "rb") as stream:
                    before = _regular(stream.fileno())
                    if _identity(before) != _identity(info):
                        raise ValueError("source file changed")
                    if size + before.st_size > max_bytes:
                        raise ValueError("artifact byte limit exceeded")
                    digest = hashlib.sha256()
                    out_fd = None
                    count = 0
                    try:
                        if target is not None:
                            out_fd = os.open(
                                target / name,
                                os.O_WRONLY | os.O_CREAT | os.O_EXCL,
                                0o400,
                            )
                        while chunk := stream.read(1024 * 1024):
                            size += len(chunk)
                            count += len(chunk)
                            if size > max_bytes:
                                raise ValueError("artifact byte limit exceeded")
                            digest.update(chunk)
                            if out_fd is not None:
                                if free_guard is not None:
                                    free_guard(len(chunk))
                                remaining = memoryview(chunk)
                                while remaining:
                                    remaining = remaining[os.write(out_fd, remaining) :]
                            if progress is not None:
                                progress(phase, len(chunk))
                        if (
                            _identity(before) != _identity(os.fstat(stream.fileno()))
                            or count != before.st_size
                        ):
                            raise ValueError("source file changed during copy")
                        if out_fd is not None:
                            os.fsync(out_fd)
                    finally:
                        if out_fd is not None:
                            os.close(out_fd)
                    entries.append(
                        {
                            "path": rel.as_posix(),
                            "size": count,
                            "sha256": digest.hexdigest(),
                        }
                    )
        if _identity(before_dir) != _identity(os.fstat(fd)):
            raise ValueError("source directory changed during copy")
        if target is not None:
            out_dir = _directory(target)
            os.fchmod(out_dir, 0o500)
            os.fsync(out_dir)
            os.close(out_dir)

    fd = _directory(source)
    try:
        visit(fd, Path(), destination)
    finally:
        os.close(fd)
    return entries


def _check_validation(value: Validation, binding: ExecutionBinding) -> Validation:
    if not isinstance(value, Validation) or not isinstance(value.results, tuple):
        raise ValueError("validator must return typed Validation")
    if value.failure is not None and not isinstance(value.failure, Failure):
        raise ValueError("validator failure must be typed")
    if any(
        not isinstance(r, ConditionResult) or r.binding_sha256 != binding.sha256
        for r in value.results
    ):
        raise ValueError("cross-attempt validator results")
    canonical_json(asdict(value))
    return value


def _read_publication(
    path: Path,
    protocol: FrozenProtocol,
    binding: ExecutionBinding,
    *,
    validator_sha256: str,
    max_files: int,
    files: Callable[[Path], list[dict]],
    validator: Callable[[FrozenProtocol, ExecutionBinding, Path], Validation]
    | None = None,
    require_cleanup: bool = False,
) -> PublishedAttempt:
    if binding.key not in protocol.group_keys():
        raise ValueError("binding is outside frozen protocol")
    manifest = read_json(
        path / "manifest.json", max_bytes=max(1048576, max_files * 1024)
    )
    package = manifest.pop("package_sha256", None)
    if package != content_hash(manifest):
        raise ValueError("publication manifest hash mismatch")
    schema = manifest.get("schema")
    if (
        schema not in {"robotactile.publication.v1", "robotactile.publication.v2"}
        or manifest.get("binding_sha256") != binding.sha256
        or manifest.get("binding") != asdict(binding)
        or manifest.get("protocol_sha256") != protocol.sha256
        or manifest.get("protocol") != protocol.document
        or manifest.get("evidence_tier") != protocol.document["evidence_tier"]
        or manifest.get("validator_sha256") != validator_sha256
    ):
        raise ValueError("publication binding, protocol or validator mismatch")
    if schema == "robotactile.publication.v2":
        if not isinstance(manifest.get("cleanup_receipt"), dict):
            raise ValueError("publication lacks a verifiable external cleanup receipt")
        receipt = CleanupReceipt.from_dict(manifest["cleanup_receipt"])
        if not receipt.verified or receipt.owner.binding_sha256 != binding.sha256:
            raise ValueError(
                "publication cleanup is unverified or belongs to another binding"
            )
    elif require_cleanup:
        raise ValueError(
            "legacy publication.v1 has no verifiable external cleanup receipt"
        )
    expected_files = manifest.get("files")
    if files(path / "payload") != expected_files:
        raise ValueError("published file hash mismatch")
    raw = read_json(path / "validation.json")
    if raw != manifest.get("validation"):
        raise ValueError("publication validation mismatch")
    failure = raw["failure"]
    value = _check_validation(
        Validation(
            tuple(ConditionResult(**r) for r in raw["results"]),
            Failure.from_dict(failure) if failure else None,
        ),
        binding,
    )
    if validator is not None:
        revalidated = _check_validation(
            validator(protocol, binding, path / "payload"), binding
        )
        if files(path / "payload") != expected_files:
            raise ValueError("validator modified frozen snapshot")
        if (
            read_json(path / "manifest.json", max_bytes=max(1048576, max_files * 1024))
            != {**manifest, "package_sha256": package}
            or read_json(path / "validation.json") != raw
        ):
            raise ValueError("validator modified frozen publication metadata")
        if revalidated != value:
            raise ValueError(
                "independent validator disagrees with published validation"
            )
    return PublishedAttempt(
        binding.sha256,
        package,
        path,
        validator_sha256,
        value.results,
        value.failure,
        manifest["evidence_tier"],
    )


def read_publication(
    path: Path,
    protocol: FrozenProtocol,
    binding: ExecutionBinding,
    *,
    validator: Callable[[FrozenProtocol, ExecutionBinding, Path], Validation],
    validator_sha256: str,
    max_files: int = 10000,
    max_bytes: int = 1073741824,
) -> PublishedAttempt:
    """Read and revalidate one explicit immutable package without store creation.

    The caller supplies trusted validator code and its expected identity; nothing
    is imported from the package. Hashes detect drift, not malicious re-signing.
    External cleanup is a recorded controller observation, not a fresh GPU probe.
    Legacy packages lacking that observation are deliberately unverifiable here.
    """
    require_sha256(validator_sha256)
    if not callable(validator):
        raise ValueError("explicit callable validator required")
    if any(type(v) is not int or v < 1 for v in (max_files, max_bytes)):
        raise ValueError("positive artifact quotas required")
    path = Path(path)
    # Check ancestors before abspath normalizes traversal away.
    fd = _directory(path)
    os.close(fd)
    path = Path(os.path.abspath(path))
    return _read_publication(
        path,
        protocol,
        binding,
        validator_sha256=validator_sha256,
        max_files=max_files,
        files=lambda source: _scan_files(
            source, max_files=max_files, max_bytes=max_bytes
        ),
        validator=validator,
        require_cleanup=True,
    )


class ArtifactStore:
    def __init__(
        self,
        root: Path,
        *,
        validator: Callable[[FrozenProtocol, ExecutionBinding, Path], Validation],
        validator_sha256: str,
        max_files: int,
        max_bytes: int,
        budget: StorageBudget | None = None,
        progress: Callable[[str, int], None] | None = None,
    ):
        require_sha256(validator_sha256)
        if any(type(v) is not int or v < 1 for v in (max_files, max_bytes)):
            raise ValueError("positive artifact quotas required")
        self.root = Path(os.path.abspath(root))
        self.validator = validator
        self.validator_sha256 = validator_sha256
        self.max_files, self.max_bytes = max_files, max_bytes
        if budget is not None and not isinstance(budget, StorageBudget):
            raise ValueError("typed StorageBudget required")
        self.budget = budget
        self.progress = progress
        self.metadata_limit = max(1048576, max_files * 1024)
        self.reservation_bytes = max_bytes + 2 * self.metadata_limit + 4096
        with suppress(FileExistsError):
            self.root.mkdir(mode=0o700)
        fd = self._root_fd()
        os.fsync(fd)
        os.close(fd)
        fd = _directory(self.root.parent)
        os.fsync(fd)
        os.close(fd)
        with self._named_lock(".capacity.lock"):
            policy_path = self.root / ".budget.json"
            policy = (
                {
                    "budget": asdict(budget),
                    "max_files": max_files,
                    "max_bytes": max_bytes,
                }
                if budget
                else None
            )
            if os.path.lexists(policy_path):
                self._refresh_budget()
            elif budget:
                self._guard(len((canonical_json(policy) + "\n").encode()))
                write_json(policy_path, policy)

    def _refresh_budget(self) -> None:
        path = self.root / ".budget.json"
        if not os.path.lexists(path):
            return
        policy = read_json(path)
        if (
            policy["max_files"] != self.max_files
            or policy["max_bytes"] != self.max_bytes
        ):
            raise ValueError(
                "per-attempt quotas differ from the persistent store policy"
            )
        self.budget = StorageBudget(**policy["budget"])

    def configure_budget(self, budget: StorageBudget) -> None:
        """Explicit infrastructure change; never deletes or invalidates old packages.

        Existing roots always reopen with their saved policy. Call this method
        explicitly to apply changed limits; all instances reload it under lock.
        Lowering limits below current usage blocks new work, not recovery/release.
        """
        if not isinstance(budget, StorageBudget):
            raise ValueError("typed StorageBudget required")
        with self._named_lock(".capacity.lock"):
            self._refresh_budget()
            policy = {
                "budget": asdict(budget),
                "max_files": self.max_files,
                "max_bytes": self.max_bytes,
            }
            path = self.root / ".budget.json"
            if not path.exists() or read_json(path) != policy:
                # Small controller configuration metadata must remain writable
                # even when a newly lowered logical budget is already exceeded.
                write_json(path, policy, replace=True)
            self.budget = budget

    def _tree_bytes(self, path: Path) -> int:
        """Logical regular-file bytes, including all metadata and failed snapshots."""
        fd = _directory(path)
        try:
            total = 0
            metadata_stage = path.parent == self.root and path.name.startswith(
                ".staging-"
            )
            seen = set()
            for name in os.listdir(fd):
                try:
                    info = os.stat(name, dir_fd=fd, follow_symlinks=False)
                except FileNotFoundError:
                    # Lockless atomic JSON publication may remove its temp name.
                    if metadata_stage and name.startswith(".json-"):
                        continue
                    raise
                if stat.S_ISDIR(info.st_mode):
                    total += self._tree_bytes(path / name)
                elif stat.S_ISREG(info.st_mode) and (
                    info.st_nlink == 1
                    or (
                        metadata_stage
                        and info.st_nlink in (0, 2)
                        and (
                            name.startswith(".json-")
                            or name in {"validation.json", "manifest.json"}
                        )
                    )
                ):
                    identity = (info.st_dev, info.st_ino)
                    if identity not in seen:
                        total += info.st_size
                        seen.add(identity)
                else:
                    raise ValueError("unsafe entry in private artifact store")
            return total
        finally:
            os.close(fd)

    def _reservations(self) -> dict[str, dict]:
        records = {
            p.name.removeprefix(".reservation-").removesuffix(".json"): read_json(p)
            for p in self.root.glob(".reservation-*.json")
        }
        for digest, record in records.items():
            binding = ExecutionBinding.from_dict(record["binding"])
            if binding.sha256 != digest:
                raise ValueError("reservation binding identity mismatch")
            self._reservation_phase(record, binding)
        return records

    @staticmethod
    def _reservation_phase(record: dict, binding: ExecutionBinding) -> str:
        # Old reservations remain execution promises until verified cleanup is
        # durably recorded. A stage alone never proves external cleanup.
        phase = record.get("phase", "execution")
        if phase not in {"execution", "publication"}:
            raise ValueError("invalid reservation lifecycle phase")
        if phase == "publication":
            receipt = CleanupReceipt.from_dict(record["cleanup_receipt"])
            if not receipt.verified or receipt.owner.binding_sha256 != binding.sha256:
                raise ValueError("publication reservation lacks bound verified cleanup")
        return phase

    def reserved_bindings(self) -> tuple[ExecutionBinding, ...]:
        """Cheap original reservation identities; no payload or scientific reads."""
        with self._named_lock(".capacity.lock"):
            bindings = []
            for digest, record in self._reservations().items():
                binding = ExecutionBinding.from_dict(record["binding"])
                if binding.sha256 != digest:
                    raise ValueError("reservation binding identity mismatch")
                bindings.append(binding)
            return tuple(bindings)

    def _remaining(self, digest: str, record: dict, sizes: dict[str, int]) -> int:
        if os.path.lexists(self.root / digest):
            return 0
        consumed = sizes[f".reservation-{digest}.json"]
        stage = record["stage"]
        if stage is not None:
            if (
                not isinstance(stage, str)
                or not stage.startswith(".staging-")
                or Path(stage).name != stage
            ):
                raise ValueError("invalid reservation staging identity")
            consumed += sizes.get(stage, 0)
            consumed += sizes.get("index:" + stage, 0)
        return max(0, record["reserved_bytes"] - consumed)

    def _capacity_index(self) -> dict:
        """Recoverable bookkeeping, never a substitute for scientific validation."""
        self._capacity_index_valid = False
        try:
            document = read_json(
                self.root / ".capacity-index.json", max_bytes=16 * 1024 * 1024
            )
        except (FileNotFoundError, ValueError):
            return {}
        if document.get("schema") != "robotactile.capacity-index.v1" or not isinstance(
            document.get("entries"), dict
        ):
            return {}
        entries = document["entries"]
        if any(
            not isinstance(name, str)
            or Path(name).name != name
            or not isinstance(entry, dict)
            or entry.get("kind") not in {"package", "active", "retained", "archived"}
            or type(entry.get("bytes")) is not int
            or entry["bytes"] < 0
            or not isinstance(entry.get("identity"), list)
            for name, entry in entries.items()
        ):
            return {}
        self._capacity_index_valid = True
        return entries

    def _save_capacity_index(self, entries: dict) -> None:
        document = {"schema": "robotactile.capacity-index.v1", "entries": entries}
        path = self.root / ".capacity-index.json"
        previous = self._capacity_index()
        if not self._capacity_index_valid or previous != entries:
            # Atomic replacement temporarily needs the complete new metadata file.
            self._free_guard(len((canonical_json(document) + "\n").encode()))
            write_json(path, document, replace=path.exists())

    def _capacity_entry(self, path: Path, size: int, kind: str) -> dict:
        return {
            "identity": list(_identity(path.stat(follow_symlinks=False))),
            "bytes": size,
            "kind": kind,
        }

    def _index_stage(self, stage: Path, size: int, *, sealed: bool = False) -> None:
        """Caller holds capacity lock; active copies stay fully envelope-backed."""
        entries = self._capacity_index()
        entries[stage.name] = self._capacity_entry(
            stage, size, "retained" if sealed else "active"
        )
        self._save_capacity_index(entries)

    def _seal_stage(self, stage: Path) -> None:
        """Only after the binding's writer has stopped; preserve every failed byte."""
        if stage.parent != self.root or not stage.name.startswith(".staging-"):
            raise ValueError("invalid reservation staging identity")
        entries = self._capacity_index()
        entry = entries.get(stage.name)
        identity = list(_identity(stage.stat(follow_symlinks=False)))
        if entry and entry["kind"] == "retained" and entry["identity"] == identity:
            return
        size = self._tree_bytes(stage)
        self._index_stage(stage, size, sealed=True)

    def _package_bytes(self, path: Path) -> int:
        """Immutable package accounting reads only its bounded metadata, not payload."""
        manifest = read_json(path / "manifest.json", self.metadata_limit)
        files = manifest.get("files")
        if (
            manifest.get("schema")
            not in {"robotactile.publication.v1", "robotactile.publication.v2"}
            or manifest.get("binding_sha256") != path.name
            or not isinstance(files, list)
            or any(
                not isinstance(row, dict)
                or type(row.get("size")) is not int
                or row["size"] < 0
                for row in files
            )
        ):
            raise ValueError("invalid publication capacity metadata")
        metadata = 0
        for name in ("manifest.json", "validation.json"):
            fd = os.open(path / name, os.O_RDONLY | os.O_NOFOLLOW)
            try:
                metadata += _regular(fd).st_size
            finally:
                os.close(fd)
        return sum(row["size"] for row in files) + metadata

    def _usage(self) -> dict:
        records = self._reservations()
        previous = self._capacity_index()
        entries = {}
        active = {
            record["stage"]
            for record in records.values()
            if record["stage"] is not None
        }
        sizes = {}
        fd = self._root_fd()
        try:
            for name in os.listdir(fd):
                info = os.stat(name, dir_fd=fd, follow_symlinks=False)
                if stat.S_ISDIR(info.st_mode):
                    path = self.root / name
                    cached = previous.get(name)
                    identity = list(_identity(info))
                    if cached and (
                        cached["identity"] == identity
                        or (name in active and cached["kind"] == "active")
                    ):
                        entry = {**cached, "identity": identity}
                    elif (
                        len(name) == 64
                        and all(c in "0123456789abcdef" for c in name)
                        and (path / "manifest.json").exists()
                    ):
                        entry = self._capacity_entry(
                            path, self._package_bytes(path), "package"
                        )
                    else:
                        # Legacy / crash leftovers are measured once, never zeroed.
                        entry = self._capacity_entry(
                            path,
                            self._tree_bytes(path),
                            "active" if name in active else "retained",
                        )
                    entries[name] = entry
                    sizes[name] = entry["bytes"]
                elif stat.S_ISREG(info.st_mode) and info.st_nlink == 1:
                    sizes[name] = info.st_size
                else:
                    raise ValueError("unsafe entry in private artifact store")
        finally:
            os.close(fd)
        self._save_capacity_index(entries)
        sizes[".capacity-index.json"] = (
            (self.root / ".capacity-index.json").stat().st_size
        )
        # Allocate each entry's metadata to its stage envelope. Index header and
        # committed/retained entries remain ordinary charged store metadata.
        overhead = {}
        for ordinal, (name, entry) in enumerate(sorted(entries.items())):
            overhead["index:" + name] = (
                len(canonical_json(name).encode())
                + 1
                + len(canonical_json(entry).encode())
                + (1 if ordinal else 0)
            )
        remaining = {
            digest: self._remaining(digest, record, {**sizes, **overhead})
            for digest, record in records.items()
        }
        resident = sum(sizes.values())
        # Preserve terminal packages in place without charging them as active
        # promises. Existing capacity indexes already persist this distinction.
        archived = sum(
            sizes[name] for name, entry in entries.items()
            if entry["kind"] == "archived" and name not in records
        )
        used = resident - archived
        filesystem = os.statvfs(self.root)
        publication_attempts = sum(
            record.get("phase", "execution") == "publication"
            for record in records.values()
        )
        return {
            "enabled": self.budget is not None,
            "used_bytes": used,
            "resident_bytes": resident,
            "archived_bytes": archived,
            "reserved_bytes": sum(remaining.values()),
            "charged_bytes": used + sum(remaining.values()),
            "pending_attempts": len(records),
            "execution_attempts": len(records) - publication_attempts,
            "publication_attempts": publication_attempts,
            "publication_available": (
                max(0, self.budget.max_pending_attempts - publication_attempts)
                if self.budget else None
            ),
            "free_bytes": filesystem.f_bavail * filesystem.f_frsize,
            "reservation_bytes_per_attempt": self.reservation_bytes,
            "budget": asdict(self.budget) if self.budget else None,
            "remaining": remaining,
            "usage_exact": not any(
                entry["kind"] == "active" for entry in entries.values()
            ),
        }

    def _guard(
        self,
        additional: int,
        binding: ExecutionBinding | None = None,
        *,
        usage: dict | None = None,
    ) -> None:
        if self.budget is None:
            return
        usage = self._usage() if usage is None else usage
        own = usage["remaining"].get(binding.sha256, 0) if binding else 0
        if (
            usage["charged_bytes"] + max(0, additional - own)
            > self.budget.max_store_bytes
        ):
            raise CapacityBlocked("artifact store byte budget exhausted")
        if usage["free_bytes"] < self.budget.min_free_bytes + additional:
            raise CapacityBlocked("artifact filesystem free-space floor reached")

    def _free_guard(self, additional: int) -> None:
        """Constant-time physical check within a fully reserved publication."""
        if self.budget is not None:
            fs = os.statvfs(self.root)
            if fs.f_bavail * fs.f_frsize < self.budget.min_free_bytes + additional:
                raise CapacityBlocked("artifact filesystem free-space floor reached")

    def reserve(
        self,
        binding: ExecutionBinding,
        workspace_parent: Path,
        *,
        blocking: bool = True,
        execution_limit: int | None = None,
    ) -> None:
        """Reserve execution and its full future publication byte envelope.

        Execution slots are bounded by the controller's GPU pool; the separate
        max_pending_attempts budget bounds publication reservations. A completed
        execution retains its slot if that buffer is full, providing bounded
        backpressure without relinquishing its promised storage.
        """
        if execution_limit is not None and (
            type(execution_limit) is not int or execution_limit < 1
        ):
            raise ValueError("positive execution limit required")
        with self._named_lock(".capacity.lock", blocking=blocking):
            self._refresh_budget()
            if self.budget is None:
                return
            path = self.root / f".reservation-{binding.sha256}.json"
            workspace_parent = Path(os.path.abspath(workspace_parent))
            if os.path.lexists(path):
                old = read_json(path)
                if old["binding"] != asdict(binding) or old["workspace_parent"] != str(
                    workspace_parent
                ):
                    raise ValueError("reservation identity changed")
                self._reservation_phase(old, binding)
                return
            usage = self._usage()
            limit = execution_limit or self.budget.max_pending_attempts
            if usage["execution_attempts"] >= limit:
                raise CapacityBlocked("execution attempt capacity exhausted")
            if usage["publication_attempts"] >= self.budget.max_pending_attempts:
                raise CapacityBlocked("publication buffer capacity exhausted")
            self._guard(self.reservation_bytes, usage=usage)
            fd = _directory(workspace_parent)
            try:
                fs = os.fstatvfs(fd)
                workspace_device = os.fstat(fd).st_dev
                root_device = self.root.stat().st_dev
                worker_promises: dict[int, int] = {}
                for reserved in self._reservations().values():
                    # Execution reserves both future worker output and its
                    # private copy. Verified publication-phase cleanup means
                    # existing worker output is already reflected in f_bavail.
                    if reserved.get("phase", "execution") == "execution":
                        device = reserved["workspace_device"]
                        worker_promises[device] = (
                            worker_promises.get(device, 0) + self.max_bytes
                        )
                root_needed = (
                    self.budget.min_free_bytes
                    + usage["reserved_bytes"]
                    + worker_promises.get(root_device, 0)
                    + self.reservation_bytes
                    + (self.max_bytes if workspace_device == root_device else 0)
                )
                worker_needed = (
                    root_needed
                    if workspace_device == root_device
                    else self.budget.min_free_bytes
                    + worker_promises.get(workspace_device, 0)
                    + self.max_bytes
                )
                if fs.f_bavail * fs.f_frsize < worker_needed:
                    raise CapacityBlocked("worker filesystem free-space floor reached")
            finally:
                os.close(fd)
            if usage["free_bytes"] < root_needed:
                raise CapacityBlocked(
                    "artifact filesystem cannot back outstanding reservations"
                )
            record = {
                "binding": asdict(binding),
                "workspace_parent": str(workspace_parent),
                "workspace_device": workspace_device,
                "reserved_bytes": self.reservation_bytes,
                "stage": None,
                "phase": "execution",
            }
            if len((canonical_json(record) + "\n").encode()) > 4096:
                raise CapacityBlocked("reservation metadata exceeds fixed envelope")
            write_json(path, record)

    def finish_execution(
        self,
        binding: ExecutionBinding,
        receipt: CleanupReceipt,
        *,
        blocking: bool = False,
    ) -> bool:
        """Persist verified cleanup before the controller releases a GPU owner.

        Full publication buffers leave the original execution reservation intact.
        Retrying after a crash or lock contention is safe; only release() removes
        the byte promise, after terminal ledger registration. Returns True only
        for the first durable transition; repeated observations return False.
        """
        with self._lock(binding, blocking=blocking), self._named_lock(
            ".capacity.lock", blocking=blocking
        ):
            self._refresh_budget()
            return self._finish_execution(binding, receipt)

    def _finish_execution(
        self, binding: ExecutionBinding, receipt: CleanupReceipt
    ) -> bool:
        """Caller holds binding and capacity locks; no payload reads or deletes."""
        if (
            not isinstance(receipt, CleanupReceipt)
            or not receipt.verified
            or receipt.owner.binding_sha256 != binding.sha256
        ):
            raise ValueError("verified cleanup for this binding required")
        if self.budget is None:
            return False
        path = self.root / f".reservation-{binding.sha256}.json"
        if not path.exists():
            raise CapacityBlocked("reserve this attempt before finishing execution")
        record = read_json(path)
        if record["binding"] != asdict(binding):
            raise ValueError("reservation binding mismatch")
        if self._reservation_phase(record, binding) == "publication":
            previous = CleanupReceipt.from_dict(record["cleanup_receipt"])
            if previous.owner != receipt.owner:
                raise ValueError("reservation cleanup owner changed")
            return False
        publications = sum(
            value.get("phase", "execution") == "publication"
            for value in self._reservations().values()
        )
        if publications >= self.budget.max_pending_attempts:
            raise CapacityBlocked("publication buffer capacity exhausted")
        record = {
            **record,
            "phase": "publication",
            "cleanup_receipt": asdict(receipt),
        }
        size = len((canonical_json(record) + "\n").encode())
        if size > 4096:
            raise CapacityBlocked("reservation metadata exceeds fixed envelope")
        self._free_guard(size)
        write_json(path, record, replace=True)
        return True

    def release(
        self, binding: ExecutionBinding, *, blocking: bool = True,
        publication_complete: bool = False,
    ) -> None:
        """Release bookkeeping only, after terminal ledger registration.

        With blocking=False, either busy lock raises BlockingIOError before any
        reservation mutation. The controller can retain its outcome and retry.
        Metadata I/O and retained-stage accounting still run synchronously.
        """
        with self._lock(binding, blocking=blocking), self._named_lock(
            ".capacity.lock", blocking=blocking
        ):
            self._refresh_budget()
            if self.budget is None:
                return
            if publication_complete:
                package = self.root / binding.sha256
                if os.path.lexists(package):
                    entries = self._capacity_index()
                    previous = entries.get(binding.sha256)
                    identity = list(_identity(package.stat(follow_symlinks=False)))
                    if not (previous and previous["kind"] == "archived"
                            and previous["identity"] == identity):
                        size = self._package_bytes(package)
                        entries[binding.sha256] = self._capacity_entry(
                            package, size, "archived"
                        )
                        self._save_capacity_index(entries)
            path = self.root / f".reservation-{binding.sha256}.json"
            try:
                record = read_json(path)
            except FileNotFoundError:
                return
            if record["binding"] != asdict(binding):
                raise ValueError("reservation binding mismatch")
            if record["stage"] is not None and (self.root / record["stage"]).exists():
                self._seal_stage(self.root / record["stage"])
            path.unlink()
            fd = self._root_fd()
            os.fsync(fd)
            os.close(fd)

    def capacity_status(self) -> dict:
        try:
            with self._named_lock(".capacity.lock", blocking=False):
                self._refresh_budget()
                if self.budget is None:
                    return {"enabled": False, "state": "ready", "budget": None}
                usage = self._usage()
                del usage["remaining"]
                return {**usage, "state": "ready"}
        except BlockingIOError:
            # Never stall the controller/watchdog loop behind validator or disk
            # work. Do not invent zero usage, free capacity, or pending counts.
            return {
                "enabled": True if self.budget else None,
                "state": "busy",
                "stale": True,
                "budget": asdict(self.budget) if self.budget else None,
            }

    def _root_fd(self) -> int:
        fd = _directory(self.root)
        info = os.fstat(fd)
        if info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != 0o700:
            os.close(fd)
            raise ValueError("artifact root must be owned and mode 0700")
        return fd

    @contextmanager
    def _lock(self, binding: ExecutionBinding, *, blocking: bool = True):
        with self._named_lock(".lock-" + binding.sha256, blocking=blocking):
            yield

    @contextmanager
    def _named_lock(self, name: str, *, blocking: bool = True):
        root = self._root_fd()
        fd = None
        try:
            flags = os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK
            try:
                fd = os.open(name, flags | os.O_CREAT | os.O_EXCL, 0o600, dir_fd=root)
            except FileExistsError:
                fd = os.open(name, flags, dir_fd=root)
            _regular(fd)
            fcntl.flock(fd, fcntl.LOCK_EX | (0 if blocking else fcntl.LOCK_NB))
            yield
        finally:
            if fd is not None:
                os.close(fd)
            os.close(root)

    def _files(
        self,
        source: Path,
        destination: Path | None = None,
        *,
        capacity_binding: ExecutionBinding | None = None,
    ) -> list[dict]:
        return _scan_files(
            source,
            destination,
            max_files=self.max_files,
            max_bytes=self.max_bytes,
            free_guard=self._free_guard if capacity_binding is not None else None,
            progress=self.progress,
        )

    def _progress(self, phase: str) -> None:
        if self.progress is not None:
            self.progress(phase, 0)

    def _validation(
        self, protocol: FrozenProtocol, binding: ExecutionBinding, payload: Path
    ) -> Validation:
        self._progress("validate")
        return _check_validation(self.validator(protocol, binding, payload), binding)

    def _check_binding(
        self, protocol: FrozenProtocol, binding: ExecutionBinding
    ) -> None:
        if binding.key not in protocol.group_keys():
            raise ValueError("binding is outside frozen protocol")

    def publish(
        self,
        protocol: FrozenProtocol,
        binding: ExecutionBinding,
        source: Path | None,
        receipt: CleanupReceipt,
    ) -> PublishedAttempt:
        self._check_binding(protocol, binding)
        if (
            not isinstance(receipt, CleanupReceipt)
            or not receipt.verified
            or receipt.owner.binding_sha256 != binding.sha256
        ):
            raise ValueError(
                "verified cleanup for this binding required before source reads"
            )
        with self._lock(binding):
            self._progress("recover")
            # Recovery hashes and source comparisons never hold capacity locks.
            if self.budget:
                previous = self._recover(protocol, binding)
                if previous is not None:
                    # No new snapshot or capacity reservation is needed to finish
                    # a publication that predates a controller/ledger crash.
                    previous_manifest = read_json(
                        previous.path / "manifest.json", self.metadata_limit
                    )
                    if (
                        previous_manifest.get("source_missing", False)
                        != (source is None)
                        or (self._files(source) if source is not None else [])
                        != previous_manifest["files"]
                    ):
                        raise FileExistsError(
                            "conflicting package: immutable attempt already published"
                        )
                    with self._named_lock(".capacity.lock"):
                        self._refresh_budget()
                        if (self.root / f".reservation-{binding.sha256}.json").exists():
                            self._finish_execution(binding, receipt)
                    return previous
            with self._named_lock(".capacity.lock"):
                self._refresh_budget()
                self._finish_execution(binding, receipt)
                self._progress("stage")
                stage = self._begin_stage(binding)
            try:
                return self._publish_stage(protocol, binding, source, receipt, stage)
            except BaseException:
                if self.budget and stage.exists():
                    with self._named_lock(".capacity.lock"):
                        self._seal_stage(stage)
                raise

    def _publish_stage(self, protocol, binding, source, receipt, stage):
        """Binding lock remains held; copying and validation stay outside capacity lock."""
        payload = stage / "payload"
        payload.mkdir(mode=0o700)
        files = (
            self._files(
                source, payload, capacity_binding=binding if self.budget else None
            )
            if source is not None
            else []
        )
        if self.budget:
            with self._named_lock(".capacity.lock"):
                self._index_stage(stage, sum(row["size"] for row in files))
        if source is None:
            payload.chmod(0o500)
            fd = _directory(payload)
            os.fsync(fd)
            os.close(fd)
        validation = self._validation(protocol, binding, payload)
        if self._files(payload) != files:
            raise ValueError("validator modified frozen snapshot")
        validation_doc = json.loads(canonical_json(asdict(validation)))
        manifest = {
            "schema": "robotactile.publication.v2",
            "cleanup_receipt": asdict(receipt),
            "binding": asdict(binding),
            "binding_sha256": binding.sha256,
            "protocol": protocol.document,
            "protocol_sha256": protocol.sha256,
            "validator_sha256": self.validator_sha256,
            "files": files,
            "validation": validation_doc,
            "evidence_tier": protocol.document["evidence_tier"],
            "source_missing": source is None,
        }
        manifest["package_sha256"] = content_hash(manifest)
        self._progress("metadata")
        self._write_stage(stage, manifest, validation_doc)
        previous = self._recover(protocol, binding)
        with self._named_lock(".capacity.lock"):
            self._refresh_budget()
            self._progress("commit")
            self._finish_stage(stage, binding, manifest, validation_doc, previous)
        if previous is not None:
            return previous
        return self._published(self.root / binding.sha256, manifest, validation)

    def _begin_stage(self, binding: ExecutionBinding) -> Path:
        """Short admission transaction; caller owns capacity and binding locks."""
        if self.budget:
            reservation = self.root / f".reservation-{binding.sha256}.json"
            if not reservation.exists():
                raise CapacityBlocked("reserve this attempt before publication")
            record = read_json(reservation)
            if record["binding"] != asdict(binding):
                raise ValueError("reservation binding mismatch")
            if record["stage"] is not None and (self.root / record["stage"]).exists():
                self._seal_stage(self.root / record["stage"])
            # Retained failed snapshots need a fresh full envelope on retry.
            usage = self._usage()
            old_remaining = usage["remaining"][binding.sha256]
            if (
                usage["charged_bytes"]
                - old_remaining
                + self.reservation_bytes
                - reservation.stat().st_size
                > self.budget.max_store_bytes
            ):
                raise CapacityBlocked(
                    "retained snapshots leave no room for another publication"
                )
        stage = Path(tempfile.mkdtemp(prefix=".staging-", dir=self.root))
        if self.budget:
            self._index_stage(stage, 0)
            record["stage"] = stage.name
            self._guard(
                len((canonical_json(record) + "\n").encode()), binding, usage=usage
            )
            write_json(reservation, record, replace=True)
        return stage

    def _write_stage(self, stage, manifest, validation_doc):
        """Write and fsync bounded metadata outside the global capacity lock."""
        if self.budget:
            for value in (validation_doc, manifest):
                size = len((canonical_json(value) + "\n").encode())
                if size > self.metadata_limit:
                    raise CapacityBlocked(
                        "publication metadata exceeds reserved envelope"
                    )
                self._free_guard(size)
        write_json(stage / "validation.json", validation_doc)
        write_json(stage / "manifest.json", manifest)
        fd = _directory(stage)
        os.fsync(fd)
        os.close(fd)
        if self.budget:
            size = (
                sum(row["size"] for row in manifest["files"])
                + (stage / "manifest.json").stat().st_size
                + (stage / "validation.json").stat().st_size
            )
            with self._named_lock(".capacity.lock"):
                self._index_stage(stage, size)

    def _finish_stage(self, stage, binding, manifest, validation_doc, previous):
        """Short commit transaction; no payload reads or validator."""
        self._guard(0, binding)
        if previous is not None:
            if previous.package_sha256 != manifest["package_sha256"]:
                raise FileExistsError(
                    "conflicting package: immutable attempt already published"
                )
            return
        # Private root + per-binding flock serialize all legitimate publishers.
        # lexists also rejects dangling symlinks; no replacement is permitted.
        destination = self.root / binding.sha256
        if os.path.lexists(destination):
            raise FileExistsError("publication destination already exists")
        os.rename(stage, destination)
        fd = self._root_fd()
        os.fsync(fd)
        os.close(fd)
        if self.budget:
            entries = self._capacity_index()
            entry = entries.pop(stage.name)
            entries[destination.name] = self._capacity_entry(
                destination, entry["bytes"], "package"
            )
            self._save_capacity_index(entries)

    def recover(
        self, protocol: FrozenProtocol, binding: ExecutionBinding
    ) -> PublishedAttempt | None:
        self._check_binding(protocol, binding)
        with self._lock(binding):
            self._progress("recover")
            return self._recover(protocol, binding)

    def _recover(
        self, protocol: FrozenProtocol, binding: ExecutionBinding
    ) -> PublishedAttempt | None:
        path = self.root / binding.sha256
        if not os.path.lexists(path):
            return None
        return _read_publication(
            path,
            protocol,
            binding,
            validator_sha256=self.validator_sha256,
            max_files=self.max_files,
            files=self._files,
        )

    def _published(
        self, path: Path, manifest: dict, value: Validation
    ) -> PublishedAttempt:
        return PublishedAttempt(
            manifest["binding_sha256"],
            manifest["package_sha256"],
            path,
            self.validator_sha256,
            value.results,
            value.failure,
            manifest["evidence_tier"],
        )
