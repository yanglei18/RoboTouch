"""Stream model assets once; optional private cache for trusted immutable files.

The cache is a startup optimization, not an attestation against same-user edits.
Device/inode/size/mtime/ctime changes invalidate it. No downloads or global cache.
"""

import fcntl
import hashlib
import os
import stat
from pathlib import Path

from robotactile.artifacts import read_json, write_json

_SNAPSHOT_ATTEMPTS = 3


class _UnstableFileError(ValueError):
    """A pathname or open file changed during a snapshot attempt."""


def _identity(path: Path) -> list[int]:
    value = path.lstat()
    if not stat.S_ISREG(value.st_mode):
        raise ValueError(f"asset must be a non-symlink regular file: {path}")
    return _stat_identity(value)


def _stat_identity(value: os.stat_result) -> list[int]:
    return [
        value.st_dev,
        value.st_ino,
        value.st_size,
        value.st_mtime_ns,
        value.st_ctime_ns,
    ]


def file_sha256(path: Path, *, cache_dir: Path | None = None) -> str:
    """Hash stable file bytes; serialize concurrent requests for this file only."""
    path = path.absolute()
    if cache_dir is None:
        return _stable_snapshot(path)[0]
    if not cache_dir.is_absolute():
        raise ValueError("asset digest cache must be an absolute directory")
    cache_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    metadata = cache_dir.lstat()
    if (
        not stat.S_ISDIR(metadata.st_mode)
        or metadata.st_uid != os.getuid()
        or stat.S_IMODE(metadata.st_mode) & 0o022
    ):
        raise ValueError("asset digest cache must be private and owned by current UID")
    key = hashlib.sha256(str(path).encode()).hexdigest()
    receipt = cache_dir / f"asset-v1-{key}.json"
    fd = os.open(
        cache_dir / f"asset-v1-{key}.lock",
        os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW,
        0o600,
    )
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        identity = _identity(path)
        expected = {"path": str(path), "identity": identity}
        try:
            cached = read_json(receipt)
        except (OSError, ValueError):
            cached = {}
        digest = cached.get("sha256")
        if (
            {k: v for k, v in cached.items() if k != "sha256"} == expected
            and isinstance(digest, str)
            and len(digest) == 64
            and all(c in "0123456789abcdef" for c in digest)
        ):
            return digest
        digest, identity = _stable_snapshot(path)
        expected = {"path": str(path), "identity": identity}
        write_json(receipt, {**expected, "sha256": digest}, replace=True)
        return digest
    finally:
        os.close(fd)


def _stable_snapshot(path: Path) -> tuple[str, list[int]]:
    """Return a digest and its verified identity, retrying only identity races."""
    for attempt in range(_SNAPSHOT_ATTEMPTS):
        try:
            return _hash(path, _identity(path))
        except _UnstableFileError as exc:
            if attempt == _SNAPSHOT_ATTEMPTS - 1:
                raise ValueError(
                    f"asset did not stabilize after {_SNAPSHOT_ATTEMPTS} attempts: {path}"
                ) from exc
    raise AssertionError("snapshot attempts must be positive")


def _hash(path: Path, expected: list[int]) -> tuple[str, list[int]]:
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError as exc:
        raise _UnstableFileError(f"asset changed before hashing: {path}") from exc
    try:
        metadata = os.fstat(fd)
        if not stat.S_ISREG(metadata.st_mode):
            raise ValueError(f"asset must be a non-symlink regular file: {path}")
        identity = _stat_identity(metadata)
        # The descriptor supplies the content metadata baseline. A metadata
        # update between lstat and open is harmless if this read stays stable.
        if identity[:2] != expected[:2]:
            raise _UnstableFileError(f"asset changed before hashing: {path}")
        digest = hashlib.sha256()
        while block := os.read(fd, 1024 * 1024):
            digest.update(block)
        if _stat_identity(os.fstat(fd)) != identity:
            raise _UnstableFileError(f"asset changed while hashing: {path}")
        try:
            pathname_identity = _identity(path)
        except FileNotFoundError as exc:
            raise _UnstableFileError(f"asset changed while hashing: {path}") from exc
        if pathname_identity != identity:
            raise _UnstableFileError(f"asset changed while hashing: {path}")
        return digest.hexdigest(), identity
    finally:
        os.close(fd)
