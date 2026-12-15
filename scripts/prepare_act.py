"""Prepare local inputs for the 120 Hz UniVTAC ACT Insert Hole example."""

import argparse
import json
import os
import shlex
import subprocess
from pathlib import Path

from _downloads import download

from robotouch.model_support.act_runtime import validate_assets
from robotouch.model_support.assets.act import (
    OfficialUniVTACACTArtifactManifest,
    act_artifact_manifest_to_dict,
)
from robotouch.model_support.assets.io import canonical_json_bytes, verify_source
from robotouch.model_support.policies.univtac_official_act import OfficialACTProfile

LINEAGE = Path(__file__).resolve().parents[1] / "examples/reproduction/model-lineage.json"
TASK = "insert_hole"
DATA_REVISION = "e1aee7b0c95543b535e0146b2de3ee1bc6ddaabd"
CHECKPOINTS = f"https://huggingface.co/datasets/byml/UniVTAC/resolve/{DATA_REVISION}/checkpoints"


def prepare(weights: Path, upstream: Path, output: Path, *, fetch: bool) -> Path:
    models = json.loads(LINEAGE.read_text(encoding="utf-8"))["models"]
    pins = models["act"]["tasks"][TASK]["checkpoint"]
    manifest = OfficialUniVTACACTArtifactManifest.for_shared_root(
        task_id=TASK,
        profile=OfficialACTProfile.UNIVTAC,
        artifact_root=weights.expanduser().absolute(),
        upstream_root=upstream,
        checkpoint_sha256=pins["checkpoint_sha256"],
        stats_sha256=pins["stats_sha256"],
        encoder_sha256=pins["encoder_sha256"],
    )
    artifact = act_artifact_manifest_to_dict(manifest)
    for key in ("artifact_family", "source_sha256", "config_sha256"):
        if artifact[key] != pins[key]:
            raise ValueError(f"ACT {key} differs from {LINEAGE}")
    if manifest.upstream_commit != pins["model_code_commit"]:
        raise ValueError(f"ACT upstream commit differs from {LINEAGE}")
    if fetch:
        verify_source("act", upstream, manifest.upstream_commit)
        for name in ("checkpoint", "stats", "encoder"):
            path = getattr(manifest, name + "_path")
            if path.is_symlink() or path.exists():
                continue
            relative = path.relative_to(manifest.artifact_root).as_posix()
            print(f"Downloading {relative} ...", flush=True)
            download(f"{CHECKPOINTS}/{relative}", path, limit=512 * 1024**2,
                     sha256=pins[name + "_sha256"])
    validate_assets(manifest)

    output = output.expanduser().absolute()
    manifest_path = output / "artifact_manifest.json"
    config_path = output / "integration_config.json"
    config = {
        "schema_version": "robotactile-model-integration-config-v1",
        "integration_id": "act",
        "artifact_manifest": str(manifest_path),
        "device": "cuda:0",
        "transport": "in_process",
    }
    files = {
        manifest_path: canonical_json_bytes(artifact),
        config_path: canonical_json_bytes(config),
    }
    output.mkdir(parents=True, exist_ok=True)
    for path, data in files.items():
        if path.is_symlink() or (
            path.exists() and (not path.is_file() or path.read_bytes() != data)
        ):
            raise FileExistsError(f"Refusing to replace {path}. Choose another --output.")
    for path, data in files.items():
        if not path.exists():
            with path.open("xb") as stream:
                stream.write(data)
    return config_path


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--weights", type=Path, default=Path(".robotouch/weights/act"),
                        help="ACT root containing encoder.pth (default: .robotouch/weights/act)")
    parser.add_argument("--download", action="store_true",
                        help="Fetch missing Insert Hole weights from byml/UniVTAC (548 MB total)")
    parser.add_argument("--upstream", type=Path, default=os.environ.get("UNIVTAC_ROOT") or None,
                        help="UniVTAC checkout (default: $UNIVTAC_ROOT)")
    parser.add_argument("--output", type=Path, default=Path(".robotouch/act/insert_hole"))
    args = parser.parse_args()
    if args.upstream is None:
        parser.error("Set UNIVTAC_ROOT or pass --upstream.")
    upstream = args.upstream.expanduser().absolute()
    try:
        config = prepare(args.weights, upstream, args.output, fetch=args.download)
    except subprocess.SubprocessError:
        parser.error("Cannot read the UniVTAC Git checkout. Check UNIVTAC_ROOT and its origin.")
    except (OSError, ValueError, RuntimeError) as error:
        parser.error(str(error))
    print(f"export UNIVTAC_ROOT={shlex.quote(str(upstream))}")
    print(f"export ROBOTOUCH_ACT_CONFIG={shlex.quote(str(config))}")


if __name__ == "__main__":
    main()
