"""Read-only observed-tactile replay using an installed N0 VAE (no simulator).

Run inside the selected N0 environment. GPU use belongs under the existing node
supervisor; --device cpu is available but cross-device numeric parity is not
assumed. No rollout, policy inference, score mutation or asset download occurs.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
from dataclasses import asdict
from functools import partial
from pathlib import Path

from robotactile.artifacts import read_json, read_publication
from robotactile.model_support.n0_normalization import NORMALIZATION_REVISIONS
from robotactile.model_support.policies.n0_input_reference import (
    N0TactileProfile,
    N0TactileReference,
    WanTactileEncoder,
    validate_n0_observed_tactile_evidence,
)
from robotactile.protocol import FrozenProtocol
from robotactile.results import ExecutionBinding
from robotactile.worker import load_component


def digest(path: Path) -> str:
    value = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            value.update(chunk)
    return value.hexdigest()


def module_sources(root: Path, name: str) -> list[Path]:
    """Native distributions may expose a dependency as a module or package."""
    module = root / f"{name}.py"
    package = root / name
    if (package / "__init__.py").is_file():
        return sorted(package.rglob("*.py"))
    if module.is_file():
        return [module]
    raise ValueError(f"native source dependency is missing: {name}")


def bind_reference_assets(
    protocol: FrozenProtocol, binding: ExecutionBinding, source: Path, model: Path
) -> tuple[dict, dict[str, str]]:
    """Follow the original request's bundle pin to the selected VAE files."""
    cases = [
        c
        for c in protocol.document["semantics"]["component_cases"]
        if (c["model"], c["task"], c["seed"])
        == (binding.key.model, binding.key.task, binding.key.seed)
    ]
    if len(cases) != 1:
        raise ValueError("one original component case required")
    options = cases[0]["options"]
    if (source.resolve(), model.resolve()) != (
        Path(options["source_root"]).resolve(),
        Path(options["model_root"]).resolve(),
    ):
        raise ValueError("reference paths differ from original component")
    request_path = Path(options["request"])
    if digest(request_path) != options["request_sha256"]:
        raise ValueError("original source request changed")
    request = read_json(request_path)
    if request["base_system_id"] != (
        f"official-n0-twam.{binding.key.task}.univtac-delta."
        "n0-live-univtac-isaaclab-rgb-to-checkpoint-pil-v2"
    ):
        raise ValueError("recipe requires the official live RGB delta profile")
    bundle_path = (
        model / "serve-pools" / binding.key.task / "serve_bundle_manifest.json"
    )
    bundle_hash = digest(bundle_path)
    if bundle_hash != request["n0_serve_bundle_sha256"]:
        raise ValueError("bundle differs from original request")
    bundle = read_json(bundle_path)
    if bundle["task_id"] != binding.key.task or bundle["action_mode"] != "delta":
        raise ValueError("recipe requires the official task-bound delta bundle")
    vae_files = sorted(p for p in (model / "serve-bundle/vae").iterdir() if p.is_file())
    expected = {k: v for k, v in bundle["base_files"].items() if k.startswith("vae/")}
    if not expected or {f"vae/{p.name}" for p in vae_files} != set(expected):
        raise ValueError("VAE file inventory differs from original bundle")
    pinned = {
        str(request_path): options["request_sha256"],
        str(bundle_path): bundle_hash,
    }
    for path in vae_files:
        record = expected[f"vae/{path.name}"]
        observed = digest(path)
        if observed != record["sha256"] or path.stat().st_size != record["size"]:
            raise ValueError("VAE asset differs from original bundle")
        pinned[str(path)] = observed
    return bundle, pinned


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("plan", "publication", "source-root", "model-root", "output"):
        parser.add_argument(f"--{name}", required=True, type=Path)
    parser.add_argument("--server-sha256", required=True)
    parser.add_argument("--condition", required=True)
    parser.add_argument("--device", default="cpu")
    parser.add_argument("--query-limit", type=int)
    parser.add_argument("--atol", type=float, default=0)
    parser.add_argument(
        "--normalization-revision",
        choices=NORMALIZATION_REVISIONS,
        required=True,
        help="Select historical replay or corrected uint8 preprocessing explicitly",
    )
    args = parser.parse_args()
    if args.output.exists():
        parser.error("output already exists; preserve the original readback")
    plan = read_json(args.plan)
    manifest = read_json(args.publication / "manifest.json")
    bindings = [
        j["binding"] for j in plan["jobs"] if j["binding"] == manifest["binding"]
    ]
    if len(bindings) != 1 or bindings[0]["key"]["model"] != "n0_twam":
        parser.error("publication must match one original N0 plan job")
    binding = ExecutionBinding.from_dict(bindings[0])
    protocol = FrozenProtocol.from_dict(plan["protocol"])
    if args.condition not in protocol.document["conditions"]:
        parser.error("condition is outside original plan")
    validator = load_component(plan["validator"], plan["validator_sha256"])
    if plan["validator"] in {
        "robotactile.qualification_runtime:validate_clean_attempt",
        "robotactile.qualification_runtime:validate_engineering_attempt",
    }:
        validator = partial(validator, max_condition_bytes=plan["max_bytes"])
    native = args.source_root / "n0_twam"
    server = native / "n0_twam_server.py"
    if digest(server) != args.server_sha256:
        parser.error("selected native server source differs from caller pin")
    pool = args.model_root / "serve-pools" / binding.key.task
    bundle, pinned = bind_reference_assets(
        protocol, binding, args.source_root, args.model_root
    )
    vae_dir = args.model_root / "serve-bundle/vae"
    files = [
        server,
        native / "models/utils.py",
        *module_sources(native, "utils"),
        native / "image_resize.py",
        native / "temporal_contracts.py",
        *module_sources(native, "configs"),
    ]
    pinned.update({str(p): digest(p) for p in files})
    os.environ.update(
        TWAM_SERVE_POOL=str(pool),
        TWAM_SERVE_TASK=bundle["serve_task_id"],
        TWAM_SERVE_ACTION_MODE="delta",
        TWAM_SERVE_BUNDLE=str(vae_dir.parent),
    )
    sys.path.insert(0, str(native))
    import cv2
    import torch
    from configs import TWAM_CONFIGS
    from models.utils import WanVAEStreamingWrapper, load_vae
    from utils import FlowMatchScheduler

    cfg = TWAM_CONFIGS["multitask_server"]

    def times(steps, shift):
        scheduler = FlowMatchScheduler(shift=shift, sigma_min=0.0, extra_one_step=True)
        scheduler.set_timesteps(steps)
        return tuple(scheduler.timesteps.tolist()) + (0.0,)

    video_times = times(cfg.num_inference_steps, cfg.snr_shift)
    if cfg.video_exec_step != -1:
        video_times = video_times[: cfg.video_exec_step]
    resize = int(getattr(cfg, "tactile_resize", 0) or 0)
    slot_map = {
        "observation.images.tactile_a": "left",
        "observation.images.tactile_b": "right",
    }
    profile = N0TactileProfile(
        normalization_revision=args.normalization_revision,
        image_size=(resize, resize)
        if resize
        else (getattr(cfg, "tactile_height", 64), getattr(cfg, "tactile_width", 64)),
        slots=tuple(slot_map[k] for k in cfg.tactile_keys),
        sensor_ids=tuple(
            int((getattr(cfg, "tactile_sensor_id_map", {}) or {}).get(k, i))
            for i, k in enumerate(cfg.tactile_keys)
        ),
        reverse_channels=True,
        local_mode=str(cfg.local_tactile_mode),
        global_zero=bool(cfg.tactile_global_zero),
        dtype=str(cfg.param_dtype),
        use_cfg=cfg.guidance_scale > 1 or cfg.action_guidance_scale > 1,
        tactile_denoise=bool(cfg.server_tactile_denoise),
        action_cold_clamp=True,
        action_per_frame=cfg.action_per_frame,
        frame_chunk_size=cfg.frame_chunk_size,
        video_timesteps=video_times,
        action_timesteps=times(cfg.action_num_inference_steps, cfg.action_snr_shift),
    )
    print("Loading only the pinned tactile VAE; no transformer or rollout", flush=True)
    vae = load_vae(str(vae_dir), torch_dtype=cfg.param_dtype, torch_device=args.device)

    def factory():
        return N0TactileReference(
            profile,
            WanTactileEncoder(WanVAEStreamingWrapper(vae), dtype=profile.dtype),
            WanTactileEncoder(WanVAEStreamingWrapper(vae), dtype=profile.dtype),
        )

    report = None

    def validate_and_compare(frozen, bound, payload):
        nonlocal report
        validation = validator(frozen, bound, payload)
        if validation.failure is not None:
            raise ValueError("original publication validation failed")
        document = read_json(
            payload / "output" / f"{args.condition}.json", max_bytes=plan["max_bytes"]
        )
        report = validate_n0_observed_tactile_evidence(
            document,
            profile=profile,
            reference_factory=factory,
            atol=args.atol,
            query_limit=args.query_limit,
        )
        return validation

    publication = read_publication(
        args.publication,
        protocol,
        binding,
        validator=validate_and_compare,
        validator_sha256=plan["validator_sha256"],
        max_files=plan["max_files"],
        max_bytes=plan["max_bytes"],
    )
    if pinned != {p: digest(Path(p)) for p in pinned}:
        raise ValueError("reference source or weights changed during verification")
    result = {
        "original_package_sha256": publication.package_sha256,
        "publication_revalidated": True,
        "profile": asdict(profile),
        "reference_assets": pinned,
        "reference_device": args.device,
        "torch_version": torch.__version__,
        "opencv_version": cv2.__version__,
        "validation": report,
        "formal_results_added": 0,
        "reference_asset_scope": {
            "vae": "original protocol -> request -> bundle -> VAE weights/config",
            "native_source": "caller-pinned server and current source/config files; not original-run attestation",
            "runtime": "reported versions only; not full runtime attestation",
        },
    }
    with args.output.open("x", encoding="utf-8") as stream:
        json.dump(result, stream, indent=2)
        stream.write("\n")
    print(json.dumps(report), flush=True)


if __name__ == "__main__":
    main()
