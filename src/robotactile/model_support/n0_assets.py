"""Read the released N0 serving bundle, without importing a model or old runner.

This consumes the existing v3 manifest; it never builds/downloads/rewrites model
assets. Paths used for the child environment come from the verified manifest.
"""

from __future__ import annotations

import os
import subprocess
from collections.abc import Mapping
from pathlib import Path

from robotactile.artifacts import read_json
from robotactile.file_digest import file_sha256
from robotactile.protocol import canonical_json, require_sha256

SOURCE_REPOSITORY = "https://github.com/neoteai/N0-TWAM.git"
SOURCE_COMMIT = "c43a2160dd31c449d92b28eab52c0e2f09e4738a"
_HUB = {
    "base_repository": "NeoteAI/n0-twam-base",
    "base_revision": "dafcb053902cc7a51310780fdfdb71ff8e79c0be",
    "checkpoint_repository": "NeoteAI/n0-twam-univtac-delta",
    "checkpoint_revision": "7694e63707a8c9e69e1a1242c4ed74ee39b7bb51",
}
_TASKS = {
    task: f"univtac_{task}_rot6d_current"
    for task in (
        "insert_HDMI",
        "insert_hole",
        "insert_tube",
        "lift_bottle",
        "lift_can",
        "pull_out_key",
        "put_bottle_in_shelf",
    )
}
_TASKS["grasp_classify"] = "univtac_grasp_classify_hdf5_current"
_ROOTS = {
    "bundle_root",
    "base_root",
    "checkpoint_root",
    "serve_bundle_root",
    "serve_pool_root",
}
_FILES = {
    name: name
    for name in (
        "checkpoint",
        "config",
        "train_meta",
        "normalizer",
        "prompt_manifest",
        "serve_info",
        "serve_tasks",
    )
}
_FILES["serve_bundle_manifest"] = "serve_bundle"


def _canonical(path: Path) -> dict:
    document = read_json(path)
    if (
        not isinstance(document, dict)
        or path.read_bytes() != (canonical_json(document) + "\n").encode()
    ):
        raise ValueError(f"N0 canonical JSON object required: {path}")
    return document


def load_n0_assets(config_path: Path, *, source_root: Path) -> dict:
    """Validate one explicit integration and its actual serving bytes/source."""
    config_path = config_path.absolute()
    config = _canonical(config_path)
    if (
        set(config)
        != {
            "schema_version",
            "integration_id",
            "artifact_manifest",
            "device",
            "transport",
        }
        or config["schema_version"] != "robotactile-model-integration-config-v1"
        or config["integration_id"] != "n0_twam"
        or config["transport"] != "official_websocket"
    ):
        raise ValueError("N0 integration config identity mismatch")
    for name in ("artifact_manifest", "device"):
        if (
            not isinstance(config[name], str)
            or not config[name]
            or config[name].strip() != config[name]
            or "\x00" in config[name]
        ):
            raise ValueError(f"N0 config {name} must be an explicit string")
    selected = Path(config["artifact_manifest"])
    if not selected.is_absolute():
        if ".." in selected.parts:
            raise ValueError("relative N0 manifest cannot escape config directory")
        selected = config_path.parent / selected
    manifest = _canonical(selected)
    paths = _ROOTS | {f"{name}_path" for name in _FILES}
    hashes = {f"{name}_sha256" for name in _FILES.values()}
    scalars = {
        "action_mode",
        "schema_version",
        "task_id",
        "serve_task_id",
        "external_commit",
        *_HUB,
    }
    if set(manifest) != paths | hashes | scalars:
        raise ValueError("N0 artifact manifest fields mismatch")
    task = manifest["task_id"]
    if (
        not isinstance(task, str)
        or task not in _TASKS
        or manifest["serve_task_id"] != _TASKS[task]
        or manifest["schema_version"] != "robotactile-n0-official-artifact-v3"
        or manifest["action_mode"] != "delta"
        or manifest["external_commit"] != SOURCE_COMMIT
        or any(manifest[key] != value for key, value in _HUB.items())
    ):
        raise ValueError("N0 artifact task/release identity mismatch")
    for name in paths:
        if (
            not isinstance(manifest[name], str)
            or not Path(manifest[name]).is_absolute()
        ):
            raise ValueError(f"N0 {name} must be an absolute path")
        path = Path(manifest[name])
        if ".." in path.parts or (
            name != "bundle_root" and Path(manifest["bundle_root"]) not in path.parents
        ):
            raise ValueError(f"N0 {name} must be below bundle_root")
    for name in hashes:
        require_sha256(manifest[name])
    for name in _ROOTS:
        path = Path(manifest[name])
        if path.is_symlink() or not path.is_dir():
            raise ValueError(f"N0 {name} must be a real directory")
    _serving_paths(manifest)
    raw_cache = os.environ.get("ROBOTACTILE_N0_DIGEST_CACHE_DIR")
    if raw_cache == "":
        raise ValueError("N0 digest cache path cannot be empty")
    cache = Path(raw_cache) if raw_cache is not None else None
    for field, prefix in _FILES.items():
        if (
            file_sha256(Path(manifest[f"{field}_path"]), cache_dir=cache)
            != manifest[f"{prefix}_sha256"]
        ):
            raise ValueError(f"N0 {field} SHA256 mismatch")
    _serve_bundle(manifest, cache)
    _source_checkout(source_root, manifest["external_commit"])
    return manifest


def _serving_paths(manifest: dict) -> None:
    """Bind the released preparation layout to the files native serving selects."""
    checkpoint = Path(manifest["checkpoint_root"])
    pool = Path(manifest["serve_pool_root"])
    meta = pool / "train" / manifest["serve_task_id"] / "meta"
    expected = {
        "checkpoint_path": checkpoint
        / "transformer/diffusion_pytorch_model.safetensors",
        "config_path": checkpoint / "transformer/config.json",
        "train_meta_path": checkpoint / "train_meta.json",
        "prompt_manifest_path": checkpoint / "norm/PROMPTS.json",
        "normalizer_path": pool / "norm_stat_per_robot.json",
        "serve_info_path": meta / "info.json",
        "serve_tasks_path": meta / "tasks.jsonl",
    }
    for field, path in expected.items():
        if Path(manifest[field]) != path or path.resolve() != path:
            raise ValueError(f"N0 {field} must identify the actual native serving file")
    # The released recipe uses one unsharded safetensors checkpoint. Do not
    # validate it while allowing the native loader to prefer another format.
    transformer = checkpoint / "transformer"
    candidates = {
        path.name
        for path in transformer.iterdir()
        if path.name.endswith((".safetensors", ".bin", ".pt", ".index.json"))
    }
    if candidates != {"diffusion_pytorch_model.safetensors"}:
        raise ValueError("N0 transformer has ambiguous checkpoint candidates")


def _source_checkout(source_root: Path, expected_commit: str) -> None:
    root = source_root.absolute()
    if not root.is_dir() or root.resolve() != root:
        raise ValueError("N0 source must be an explicit real checkout")

    def git(*args: str) -> str:
        return subprocess.run(
            ["git", "-C", str(root), *args],
            check=True,
            capture_output=True,
            text=True,
            timeout=30,
        ).stdout.strip()

    origin = git("remote", "get-url", "origin").removesuffix(".git")
    if (
        git("rev-parse", "HEAD") != expected_commit
        or origin != SOURCE_REPOSITORY.removesuffix(".git")
        or git("status", "--porcelain=v1", "--untracked-files=all")
    ):
        raise ValueError("N0 source commit/origin/clean-state mismatch")


def _serve_bundle(manifest: dict, cache: Path | None) -> None:
    document = _canonical(Path(manifest["serve_bundle_manifest_path"]))
    expected = {
        **_HUB,
        "action_mode": "delta",
        "schema_version": "robotactile-n0-serve-bundle-v2",
        **{
            key: manifest[key]
            for key in (
                "normalizer_path",
                "serve_pool_root",
                "serve_task_id",
                "task_id",
            )
        },
    }
    if set(document) != {*expected, "components", "base_files", "prompt"} or any(
        document[k] != v for k, v in expected.items()
    ):
        raise ValueError("N0 serve bundle identity mismatch")
    task = _canonical(Path(manifest["serve_tasks_path"]))
    if (
        set(task) != {"task", "task_index"}
        or type(task["task_index"]) is not int
        or task["task_index"] != 0
        or not isinstance(task["task"], str)
        or not task["task"]
        or document["prompt"] != task["task"]
    ):
        raise ValueError("N0 serve bundle prompt does not match native task metadata")
    base, bundle = Path(manifest["base_root"]), Path(manifest["serve_bundle_root"])
    components = {
        "transformer": Path(manifest["checkpoint_root"]) / "transformer",
        **{name: base / name for name in ("vae", "tokenizer", "text_encoder")},
    }
    for name in ("assets", "empty_emb.pt"):
        if (base / name).exists():
            components[name] = base / name
    declared = document["components"]
    if not isinstance(declared, dict) or set(declared) != set(components):
        raise ValueError("N0 serve component inventory mismatch")
    files = {}
    for name, source in components.items():
        target, link = source.resolve(strict=True), bundle / name
        if (
            declared[name] != str(target)
            or not link.is_symlink()
            or link.resolve(strict=True) != target
        ):
            raise ValueError(f"N0 serve component link mismatch: {name}")
        if name == "transformer":
            continue
        if source.is_symlink():
            raise ValueError("N0 base component cannot be a symlink")
        if source.is_file():
            files[name] = source
            continue
        found = {}
        for current, dirs, names in os.walk(source, followlinks=False):
            if any((Path(current) / item).is_symlink() for item in dirs):
                raise ValueError("N0 base directory cannot contain symlinks")
            for item in names:
                path = Path(current) / item
                if path.is_symlink() or not path.is_file():
                    raise ValueError("N0 base must contain regular files")
                found[f"{name}/{path.relative_to(source).as_posix()}"] = path
        if not found:
            raise ValueError(f"N0 base component is empty: {source}")
        files.update(found)
    declared_files = document["base_files"]
    if not isinstance(declared_files, dict) or set(declared_files) != set(files):
        raise ValueError("N0 base file inventory mismatch")
    for name, path in files.items():
        expected_file = {
            "size": path.stat().st_size,
            "sha256": file_sha256(path, cache_dir=cache),
        }
        if declared_files[name] != expected_file:
            raise ValueError(f"N0 base file hash mismatch: {name}")


def server_environment(
    manifest: Mapping, *, save_root: Path, inherited: Mapping[str, str]
) -> dict[str, str]:
    """Use the validated paths, never a second inferred task/model directory."""
    if not (Path(manifest["serve_bundle_root"]) / "vae/config.json").is_file():
        raise FileNotFoundError("N0 serve VAE config is missing")
    return {
        **inherited,
        "TWAM_SERVE_POOL": str(manifest["serve_pool_root"]),
        "TWAM_SERVE_TASK": str(manifest["serve_task_id"]),
        "TWAM_SERVE_ACTION_MODE": str(manifest["action_mode"]),
        "TWAM_SERVE_BUNDLE": str(manifest["serve_bundle_root"]),
        "TWAM_SERVE_OUT": str(save_root),
    }
