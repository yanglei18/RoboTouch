"""Shared file/source checks for explicit, already installed model assets."""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

from robotactile.file_digest import file_sha256 as _digest
from robotactile.protocol import canonical_json

# Released source identities, not licenses for bundled weights or dependencies.
SOURCE_PINS = {
    "act": (
        "https://github.com/univtac/UniVTAC",
        "05bcd3edb92237107efa40105292a24f1a9fd761",
    ),
    "n0_vtla": (
        "https://github.com/neoteai/N0-VTLA",
        "03a0ce4d7091ca2354864796770715aa212601b7",
    ),
    "ftp1_policy": (
        "https://github.com/michaelyuancb/ftp1-policy",
        "89fa681d6c014cce28300946b7526db808e0b1c1",
    ),
    "dream_tac": (
        "https://github.com/LYFCLOUDFAN/Dream-Tac",
        "14bab51d6862fd07124745c55cd395ea5caa9fd3",
    ),
}


def canonical_json_bytes(value: object) -> bytes:
    return (canonical_json(value) + "\n").encode("utf-8")


def strict_json_bytes(raw: bytes, name: str) -> object:
    # Exact round-trip rejects duplicate keys, whitespace, BOM and non-finite
    # values, while preserving the historical ASCII + trailing-newline hash.
    value = json.loads(raw.decode("utf-8"))
    if canonical_json_bytes(value) != raw:
        raise ValueError(f"{name} must be canonical JSON")
    return value


def file_sha256(path: Path, name: str = "asset") -> str:
    selected = Path(path)
    if selected.is_symlink() or not selected.is_file():
        raise ValueError(f"{name} must be a non-symlink regular file")
    raw = os.environ.get("ROBOTACTILE_ASSET_DIGEST_CACHE_DIR")
    if raw == "":
        raise ValueError("asset digest cache path cannot be empty")
    return _digest(selected, cache_dir=Path(raw) if raw is not None else None)


def verify_source(model: str, root: Path, commit: str) -> None:
    repository, expected = SOURCE_PINS[model]
    root = Path(root).absolute()
    if commit != expected or not root.is_dir() or root.resolve() != root:
        raise ValueError(f"{model} source path/release mismatch")

    def git(*args: str) -> str:
        return subprocess.run(
            ["git", "-C", str(root), *args],
            check=True,
            capture_output=True,
            text=True,
            timeout=30,
        ).stdout.strip()

    origin = git("remote", "get-url", "origin").removesuffix(".git").rstrip("/")
    if (
        git("rev-parse", "HEAD") != expected
        or origin != repository
        or git("status", "--porcelain=v1", "--untracked-files=all")
    ):
        raise ValueError(f"{model} source commit/origin/clean-state mismatch")


def integration_manifest(config_path: Path, model: str) -> tuple[Path, str]:
    path = Path(config_path).absolute()
    config = strict_json_bytes(path.read_bytes(), "integration config")
    transport = {
        "act": "in_process",
        "dream_tac": "official_http",
        "ftp1_policy": "official_zmq",
        "n0_vtla": "official_zmq",
    }[model]
    if (
        not isinstance(config, dict)
        or set(config)
        != {
            "schema_version",
            "integration_id",
            "artifact_manifest",
            "device",
            "transport",
        }
        or config["schema_version"] != "robotactile-model-integration-config-v1"
        or config["integration_id"] != model
        or config["transport"] != transport
    ):
        raise ValueError("integration config identity mismatch")
    for field in ("artifact_manifest", "device"):
        value = config[field]
        if (
            not isinstance(value, str)
            or not value
            or value.strip() != value
            or "\x00" in value
        ):
            raise ValueError(f"integration {field} must be an explicit string")
    selected = Path(config["artifact_manifest"])
    if not selected.is_absolute():
        if ".." in selected.parts:
            raise ValueError("relative manifest cannot escape config directory")
        selected = path.parent / selected
    return selected, config["device"]
