"""Offline adapter-cadence tactile analysis; never policy or success-rate evidence."""

from __future__ import annotations

import argparse
import json
from dataclasses import asdict
from pathlib import Path

import numpy as np
from render_dynamic_noise import SLOTS, file_sha256, load_recorded_source

from robotactile.kernel.contracts import EvaluationRecord, canonical_hash
from robotactile.kernel.manifests import FaultManifest
from robotactile.kernel.streaming.session import StreamingFaultSession
from robotactile.model_support.n0_normalization import LEGACY_NORMALIZATION
from robotactile.model_support.policies.n0_input_profile import (
    N0_LIVE_UNIVTAC_INPUT_PROFILE,
    prepare_n0_image,
)
from robotactile.model_support.policies.n0_input_reference import (
    N0TactileProfile,
    N0TactileReference,
)
from robotactile.model_support.policies.tactile_availability import (
    zero_fill_observation,
)


def load_profile(path: Path) -> tuple[N0TactileProfile, dict]:
    """Bind historical JSON to legacy math; never infer a corrected revision."""
    value = json.loads(path.read_text())
    if not isinstance(value, dict):
        raise ValueError("profile JSON must be an object")
    missing_revision = "normalization_revision" not in value
    if missing_revision:
        value["normalization_revision"] = LEGACY_NORMALIZATION
    for key in (
        "image_size", "slots", "sensor_ids", "video_timesteps", "action_timesteps"
    ):
        value[key] = tuple(value[key])
    profile = N0TactileProfile(**value)
    evidence = {
        "status": (
            "legacy_missing_revision" if missing_revision
            else "caller_supplied_explicit_profile"
        ),
        "normalization_revision_source": (
            "legacy_missing_revision" if missing_revision else "explicit_profile_field"
        ),
        "path": str(path.resolve()),
        "file_sha256": file_sha256(path),
        "profile": asdict(profile),
        "profile_sha256": canonical_hash(asdict(profile)),
        "serving_match_independently_verified": False,
        "input_domain": "reference_pre_vae_float32",
    }
    return profile, evidence


def sampling_groups(frame_count: int) -> list[list[int]]:
    """Dense delivery indices, with incomplete terminal chunks excluded."""
    if frame_count < 13:
        raise ValueError("at least thirteen frames are required for a cold commit")
    groups = [[0], list(range(3, 13, 3))]
    start = 13
    while start + 23 < frame_count:
        groups.append(list(range(start + 2, start + 24, 3)))
        start += 24
    return groups


def preview_frame_count(comparisons: dict[str, dict], available: int) -> int:
    """Bind the replay prefix to a nonempty set of registered comparisons."""
    allowed = {f"{family}{index}" for family, count in (("F", 7), ("T", 3), ("C", 2), ("A", 2)) for index in range(1, count + 1)}
    if not comparisons or not set(comparisons) <= allowed:
        raise ValueError("nonempty registered comparison codes are required")
    counts = {len(value["trajectory"]) for value in comparisons.values()}
    if len(counts) != 1:
        raise ValueError("comparison trajectory lengths must agree")
    count = counts.pop()
    if count < 13 or count > available:
        raise ValueError("source must contain the complete comparison prefix")
    for value in comparisons.values():
        if [row["index"] for row in value["trajectory"]] != list(range(count)):
            raise ValueError("comparison trajectory must be a dense zero-based prefix")
    return count


def sampled_provenance(
    records: list[EvaluationRecord], indices: np.ndarray
) -> dict[str, np.ndarray]:
    """Export distinct [sample, slot] clocks; absent sources use -1 and NaN."""
    provenance = [
        [records[index].provenance_for(slot) for slot in SLOTS]
        for index in indices
    ]
    return {
        "sampled_schema": np.array("robotactile.sampled-tactile.v2"),
        "slot_ids": np.array(SLOTS),
        "delivery_indices": indices,
        "delivery_time_s": np.array([
            [records[index].observation.sensor(slot).delivery_time_s for slot in SLOTS]
            for index in indices
        ], dtype=np.float64),
        "source_indices": np.array([
            [p.source_index if p.source_index is not None else -1 for p in row]
            for row in provenance
        ], dtype=np.int64),
        "source_time_s": np.array([
            [p.source_time_s if p.source_time_s is not None else np.nan for p in row]
            for row in provenance
        ], dtype=np.float64),
    }


class InputCollector:
    """Capture genuine reference encode arguments; discard artificial return values."""

    def __init__(self) -> None:
        self.inputs: list[np.ndarray] = []

    def clear_cache(self) -> None:
        self.inputs.clear()

    def encode(self, residual: np.ndarray) -> np.ndarray:
        self.inputs.append(residual.copy())
        count = residual.shape[2]
        if count not in (1, 4, 8):
            raise ValueError("unsupported reference input temporal length")
        # Only satisfies reference's geometry checks, never exposed as features.
        return np.zeros((residual.shape[0], 1, 1 if count < 8 else 2, 1, 1), np.float32)


def collect_inputs(
    observations: list, groups: list[list[int]], profile: N0TactileProfile
) -> dict[str, list[np.ndarray]]:
    if profile.action_per_frame != 12 or profile.frame_chunk_size != 2:
        raise ValueError(
            "this replay requires action_per_frame=12 and frame_chunk_size=2"
        )
    try:
        import cv2  # noqa: F401
    except ImportError as error:
        raise RuntimeError(
            "--profile requires cv2 for the exact reference preprocessing"
        ) from error
    global_collector, local_collector = InputCollector(), InputCollector()
    reference = N0TactileReference(profile, global_collector, local_collector)
    reference.cold_start(observations[0])
    for group in groups[1:]:
        reference.commit([observations[index] for index in group])
    return {"global": global_collector.inputs, "local": local_collector.inputs}


def errors(value: np.ndarray, baseline: np.ndarray) -> dict[str, float]:
    if value.shape != baseline.shape:
        raise ValueError("metric arrays must have identical shapes")
    delta = value.astype(np.float64) - baseline.astype(np.float64)
    return {
        "mae": float(np.abs(delta).mean()),
        "rmse": float(np.sqrt(np.square(delta).mean())),
    }


def summaries(arrays: dict[str, np.ndarray]) -> dict:
    codes = [label.removesuffix("-new") for label in arrays if label.endswith("-new")]
    result = {
        "vs_clean": {
            key: errors(value, arrays["Clean"]) for key, value in arrays.items()
        },
        "new_vs_old": {
            code: errors(arrays[code + "-new"], arrays[code + "-old"])
            for code in codes
        },
        "adjacent_sample_changes": {
            key: errors(value[1:], value[:-1]) for key, value in arrays.items()
        },
    }
    return result


def write_json(path: Path, value: dict) -> None:
    path.write_text(json.dumps(value, indent=2, allow_nan=False) + "\n")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("source", "receipt", "calibration", "preview", "output"):
        parser.add_argument("--" + name, required=True, type=Path)
    parser.add_argument("--profile", type=Path)
    parser.add_argument("--codes", nargs="+", default=["F3", "T1", "T3"])
    parser.add_argument("--zero-fill-native-shape", type=int, nargs=3,
                        help="Explicit existing model-boundary zero_fill_v1 shape for A1/A2; never fills source history")
    args = parser.parse_args()
    allowed = {f"{family}{index}" for family, count in (("F", 7), ("T", 3), ("C", 2), ("A", 2)) for index in range(1, count + 1)}
    if len(set(args.codes)) != len(args.codes) or not set(args.codes) <= allowed:
        parser.error("comparison codes must be unique registered noise IDs")
    if args.zero_fill_native_shape and (min(args.zero_fill_native_shape) <= 0 or args.zero_fill_native_shape[-1] != 3):
        parser.error("zero-fill shape must be positive native H W 3")
    if args.output.exists():
        parser.error(
            "output must be a new directory; existing outputs are never overwritten"
        )
    profile = None
    profile_evidence: dict = {
        "status": "not_provided",
        "input_domain": "sampled_kernel_rgb_uint8",
    }
    if args.profile:
        profile, profile_evidence = load_profile(args.profile)
        if profile.action_per_frame != 12 or profile.frame_chunk_size != 2:
            parser.error("profile must use action_per_frame=12, frame_chunk_size=2")
    comparison_values = {
        code: json.loads((args.preview / f"{code}-comparison.json").read_text())
        for code in args.codes
    }
    # Replay only the prefix bound by the existing preview, even if the source is longer.
    with np.load(args.source, allow_pickle=False) as source:
        available_frames = len(source["tactile_rgb"])
        frame_count = preview_frame_count(comparison_values, available_frames)
        times = source["source_time_s"]
        source_hz = 1 / float(times[1] - times[0])
    loaded = load_recorded_source(
        args.source,
        args.receipt,
        args.calibration,
        active_frames=frame_count - 1,
        source_hz=source_hz,
    )
    groups = sampling_groups(frame_count)
    indices = np.array([index for group in groups for index in group], dtype=np.int64)
    conditions: dict[str, FaultManifest | None] = {"Clean": None}
    comparisons = {}
    for code in args.codes:
        path = args.preview / f"{code}-comparison.json"
        comparison = comparison_values[code]
        comparisons[code] = {"path": str(path.resolve()), "sha256": file_sha256(path)}
        for version in ("old", "new"):
            manifest = FaultManifest.from_dict(comparison[version + "_manifest"])
            if manifest.start_index < 1:
                raise ValueError(
                    "comparison manifest must preserve the Clean cold seed"
                )
            conditions[f"{code}-{version}"] = manifest
    args.output.mkdir(parents=True)
    kernel_rgb, inputs, manifests = {}, {}, {}
    for label, manifest in conditions.items():
        session = StreamingFaultSession(manifest, loaded["rest"]) if manifest else None
        delivered = [
            session.deliver_one(record) if session else record
            for record in loaded["records"]
        ]
        observations = [record.observation for record in delivered]
        payload_present = np.array([[obs.sensor(slot).payload_present for slot in SLOTS]
                                    for obs in observations], dtype=bool)
        if args.zero_fill_native_shape:
            observations = [zero_fill_observation(obs, tuple(args.zero_fill_native_shape)) for obs in observations]
        elif not payload_present.all():
            raise ValueError("missing inputs require an explicit native zero-fill shape")
        rgb = np.stack(
            [
                np.stack([observations[index].sensor(slot).payload for slot in SLOTS])
                for index in indices
            ]
        )
        manifest_value = manifest.to_dict() if manifest else None
        manifests[label] = {
            "manifest": manifest_value,
            "sha256": manifest.sha256 if manifest else None,
        }
        np.savez_compressed(
            args.output / f"{label}-sampled.npz",
            tactile_rgb=rgb,
            transport_rgb=np.stack(
                [
                    np.stack(
                        [
                            prepare_n0_image(
                                image,
                                profile=N0_LIVE_UNIVTAC_INPUT_PROFILE,
                                name=f"tactile.{slot}",
                            )
                            for slot, image in zip(SLOTS, pair, strict=True)
                        ]
                    )
                    for pair in rgb
                ]
            ),
            **sampled_provenance(delivered, indices),
            source_payload_present=payload_present[indices],
            manifest_json=np.array(json.dumps(manifest_value)),
            manifest_sha256=np.array(manifest.sha256 if manifest else ""),
        )
        kernel_rgb[label] = rgb
        if profile is not None:
            captured = collect_inputs(observations, groups, profile)
            inputs[label] = captured
            np.savez_compressed(
                args.output / f"{label}-pre-vae-inputs.npz",
                **{
                    f"{domain}_commit_{number:03d}": array
                    for domain, chunks in captured.items()
                    for number, array in enumerate(chunks)
                },
            )
    metrics = {"sampled_model_boundary_rgb_uint8" if args.zero_fill_native_shape else "sampled_kernel_rgb_uint8": summaries(kernel_rgb)}
    if inputs:
        metrics["reference_pre_vae_float32"] = {
            domain: summaries(
                {
                    label: np.concatenate(captured[domain], axis=2).transpose(
                        2, 0, 1, 3, 4
                    )
                    for label, captured in inputs.items()
                }
            )
            for domain in ("global", "local")
        }
    report = {
        "evidence_tier": "offline_reconstruction",
        "actual_encoder_capture": False,
        "pretrained_features_available": False,
        "profile_evidence": profile_evidence,
        "transport_profile": N0_LIVE_UNIVTAC_INPUT_PROFILE.to_dict(),
        "availability_adaptation": {"mode": "zero_fill_v1" if args.zero_fill_native_shape else "none",
                                    "native_shape": args.zero_fill_native_shape,
                                    "source_history_filled": False},
        "source": loaded["metadata"],
        "comparisons": comparisons,
        "manifests": manifests,
        "sampling": {
            "groups": groups,
            "full_commits": len(groups) - 1,
            "sample_count": len(indices),
            "preview_prefix_frames": frame_count,
            "source_frames_outside_preview": list(range(frame_count, available_frames)),
            "excluded_tail_indices": list(range(int(indices[-1]) + 1, frame_count)),
            "action_per_frame": 12,
            "frame_chunk_size": 2,
        },
        "limitations": [
            "Input MAE/RMSE and adjacent changes are unlearned tensor metrics, not success rate or learned features.",
            "Source contains wrist but no top view: this is not a full multimodal adapter replay.",
            "Sampling follows OfficialN0Policy.commit; no policy action inference or robot rollout was performed.",
            "Collector returns synthetic geometry placeholders solely to advance the reference; they are never saved or analyzed.",
            "Profile was supplied by caller; its agreement with deployed serving configuration requires external evidence.",
        ],
        "metrics": metrics,
    }
    write_json(args.output / "analysis.json", report)
    print(
        json.dumps(
            {
                "output": str(args.output.resolve()),
                "sample_count": len(indices),
                "full_commits": len(groups) - 1,
                "pre_vae_inputs": bool(inputs),
            }
        )
    )


if __name__ == "__main__":
    main()
