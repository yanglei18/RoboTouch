"""Execution identity for trusted research workers and optional UID separation.

The default preserves the invoking UID, including root and unmapped container
UIDs. Current-UID supervision is not a worker-resistant security boundary.
"""

from __future__ import annotations

import os
import pwd
import re
import stat
from contextlib import suppress
from dataclasses import asdict, dataclass
from pathlib import Path

User = str | int | None


def validate_user(user: User) -> None:
    """Validate configuration syntax without requiring local passwd entries."""
    if user is None:
        return
    if type(user) is int and 0 <= user < 2**32 - 1:
        return
    if isinstance(user, str) and (
        re.fullmatch(r"[A-Za-z_][A-Za-z0-9_.-]*\$?", user)
        or user.isascii()
        and user.isdecimal()
        and int(user) < 2**32 - 1
    ):
        return
    raise ValueError("user must be a username, numeric UID or None")


@dataclass(frozen=True)
class ExecutionIdentity:
    uid: int
    gid: int
    groups: tuple[int, ...]
    home: str
    name: str
    mode: str

    def __post_init__(self) -> None:
        if any(
            type(v) is not int or not 0 <= v < 2**32 - 1
            for v in (self.uid, self.gid, *self.groups)
        ):
            raise ValueError("identity requires valid numeric UID/GID/groups")
        if not isinstance(self.groups, tuple) or len(set(self.groups)) != len(
            self.groups
        ):
            raise ValueError("identity groups must be a unique tuple")
        if (
            self.mode not in {"current", "isolated"}
            or self.mode == "isolated"
            and self.uid == 0
        ):
            raise ValueError("invalid execution identity mode")
        if (
            not isinstance(self.home, str)
            or not Path(self.home).is_absolute()
            or "\0" in self.home
        ):
            raise ValueError("identity home must be an absolute path")
        if not isinstance(self.name, str) or not self.name or "\0" in self.name:
            raise ValueError("identity name must be nonempty")

    def to_dict(self) -> dict:
        return {**asdict(self), "groups": list(self.groups)}

    @classmethod
    def from_dict(cls, value: dict) -> ExecutionIdentity:
        return cls(**{**value, "groups": tuple(value["groups"])})

    def apply(self) -> None:
        """Called only in a fresh child; same UID never invokes set* syscalls."""
        current = os.geteuid()
        if current == self.uid:
            return
        if current != 0 or self.mode != "isolated" or self.uid == 0:
            raise PermissionError("only root can select a different non-root UID")
        os.setgroups(list(self.groups))
        os.setgid(self.gid)
        os.setuid(self.uid)


def resolve_identity(user: User = None) -> ExecutionIdentity:
    validate_user(user)
    current = os.geteuid()
    account = None
    if user is None or type(user) is int or isinstance(user, str) and user.isdecimal():
        uid = current if user is None else int(user)
        with suppress(KeyError):
            account = pwd.getpwuid(uid)
    else:
        try:
            account = pwd.getpwnam(user)
        except KeyError as exc:
            raise ValueError(f"unknown execution user: {user}") from exc
        uid = account.pw_uid
    if uid == current:
        home = os.environ.get("HOME") or (
            account.pw_dir if account else str(Path.cwd())
        )
        if not Path(home).is_absolute():
            home = str(Path.cwd())
        return ExecutionIdentity(
            uid,
            os.getegid(),
            tuple(sorted(set(os.getgroups()))),
            home,
            account.pw_name if account else str(uid),
            "current",
        )
    if current != 0 or uid == 0:
        raise PermissionError("only root can select a different non-root UID")
    # Explicit switching preserves the prior isolated-user behavior: no inherited
    # supplementary groups. An unmapped numeric UID uses the matching numeric GID.
    return ExecutionIdentity(
        uid,
        account.pw_gid if account else uid,
        (),
        account.pw_dir if account else "/",
        account.pw_name if account else str(uid),
        "isolated",
    )


def prepare_workspace(path: Path, user: User = None) -> Path:
    """Prepare an explicitly selected directory; do not chown in current mode."""
    identity = resolve_identity(user)
    path = Path(path)
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    info = path.lstat()
    if not stat.S_ISDIR(info.st_mode):
        raise ValueError("workspace must be a directory, not a symlink")
    if identity.mode == "isolated" and (info.st_uid, info.st_gid) != (
        identity.uid,
        identity.gid,
    ):
        os.chown(path, identity.uid, identity.gid, follow_symlinks=False)
    return path
