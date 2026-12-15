"""Bounded-memory previews of archived deliveries, never model tensor claims."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

from robotactile.kernel.contracts import array_sha256, canonical_hash
from robotactile.observation_archive import (
    evaluation_from_metadata,
    observation_from_dict,
    observation_to_dict,
)

DEFAULT_INDICES = (0, 5, 6, 10, 12, 24, 48, 96)
SCHEMA = "robotactile.observation-preview.v1"


def _collect(source: Path, indices: tuple[int, ...], expected: dict) -> dict:
    try:
        import ijson
        from ijson.common import ObjectBuilder
    except ImportError as exc:
        raise RuntimeError("Observation previews require ijson and Pillow") from exc

    targets = {}
    for root in ("", "episode."):
        for side in ("clean", "delivered"):
            targets[f"{root}observation_evidence.{side}.item"] = side
            targets[f"{root}observation_evidence.evaluation.{side}.item"] = (
                f"{side}_metadata"
            )
        targets[f"{root}inputs.item"] = "queries"
        targets[f"{root}dynamic_evidence"] = "dynamic_evidence"
    rows: dict[str, dict] = {name: {} for name in targets.values()}
    counters = dict.fromkeys(targets, 0)
    binding = {}
    builder = None
    active = None
    depth = 0
    with source.open("rb") as stream:
        for prefix, event, value in ijson.parse(stream, use_float=True):
            if builder is not None:
                builder.event(event, value)
                depth += (event in ("start_map", "start_array")) - (
                    event in ("end_map", "end_array")
                )
                if depth == 0:
                    name, index = active
                    rows[name][index] = builder.value
                    builder = None
                continue
            if event not in (
                "start_map",
                "end_map",
                "start_array",
                "end_array",
                "map_key",
            ) and (
                prefix in expected
                or prefix
                in (
                    "schema",
                    "binding_sha256",
                    "condition",
                    "condition_id",
                    "attempt_id",
                    "episode.manifest_sha256",
                    "manifest_sha256",
                    "episode.clean_trace_sha256",
                    "episode.delivered_trace_sha256",
                    "clean_trace_sha256",
                    "delivered_trace_sha256",
                )
            ):
                binding[prefix] = value
            if prefix in targets and event == "start_map":
                index = counters[prefix]
                counters[prefix] += 1
                name = targets[prefix]
                if index in indices or name in ("queries", "dynamic_evidence"):
                    builder = ObjectBuilder()
                    builder.event(event, value)
                    active, depth = (name, index), 1
    if builder is not None:
        raise ValueError("incomplete observation archive")
    for key, value in expected.items():
        if key not in binding or binding[key] != value:
            raise ValueError(f"preview binding mismatch: {key}")
    rows["binding"] = binding
    return rows


def extract_preview(
    source: Path,
    output_dir: Path,
    *,
    indices: tuple[int, ...] = DEFAULT_INDICES,
    expected_binding: dict[str, Any] | None = None,
    n0_live_profile: bool = False,
    n0_zero_shape: tuple[int, int, int] | None = None,
) -> dict:
    """Stream one condition; validate selected archives before writing any images.

    Indices are dense delivery indices, not effect-selected frames. The complete
    JSON stream is parsed, but unselected image arrays are never materialized.
    """
    import numpy as np
    from PIL import Image

    if not indices or any(type(i) is not int or i < 0 for i in indices):
        raise ValueError("indices must be nonnegative integers")
    indices = tuple(sorted(set(indices)))
    if n0_zero_shape is not None and not n0_live_profile:
        raise ValueError("zero-fill reconstruction requires explicit N0 live profile")
    source, output_dir = Path(source), Path(output_dir)
    before = source.stat()
    from ijson.common import JSONError

    try:
        rows = _collect(source, indices, expected_binding or {})
    except JSONError as exc:
        raise ValueError("invalid or incomplete source JSON") from exc
    after = source.stat()
    if (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
        raise ValueError("source changed during preview extraction")
    available = sorted(set(rows["clean"]) & set(rows["delivered"]))
    if not available or set(rows["clean"]) != set(rows["delivered"]):
        raise ValueError("missing or unmatched clean/delivered observations")
    frames, images = [], []
    dynamic_rows = {}
    dynamic = rows["dynamic_evidence"].get(0)
    if dynamic is not None:
        if dynamic.get("schema") != "robotactile.dynamic-evidence.v1" or dynamic.get(
            "evidence_sha256"
        ) != canonical_hash(
            {k: v for k, v in dynamic.items() if k != "evidence_sha256"}
        ):
            raise ValueError("dynamic evidence hash/schema mismatch")
        for field in (
            "manifest_sha256",
            "clean_trace_sha256",
            "delivered_trace_sha256",
        ):
            expected = rows["binding"].get(
                f"episode.{field}", rows["binding"].get(field)
            )
            if expected is None or dynamic.get(field) != expected:
                raise ValueError("dynamic evidence trace binding mismatch")
        for index, row in enumerate(dynamic["rows"]):
            if (
                row.get("step_index") != index
                or row.get("manifest_sha256") != dynamic["manifest_sha256"]
            ):
                raise ValueError("dynamic evidence row binding mismatch")
            if index in available:
                dynamic_rows[index] = row
        if set(dynamic_rows) != set(available):
            raise ValueError("dynamic evidence lacks sampled rows")
    identity = None
    for index in available:
        frame: dict[str, Any] = {
            "index": index,
            "usage": "delivery_only",
            "usage_scope": "query receipts only; commit consumption unverified",
            "query_indices": [],
            "model_input": {"status": "unavailable", "captured_server_tensor": False},
        }
        if index in dynamic_rows:
            frame["dynamics"] = {
                "status": "bound_diagnostics",
                "physical_authenticity_verified": False,
                "row": dynamic_rows[index],
            }
        sides = (
            ("clean", "delivered", "model_input")
            if n0_live_profile
            else ("clean", "delivered")
        )
        for side in sides:
            if side == "model_input":
                from dataclasses import replace

                from robotactile.model_support.policies.n0_input_profile import (
                    N0_LIVE_UNIVTAC_INPUT_PROFILE,
                    prepare_n0_image,
                )
                from robotactile.model_support.policies.tactile_availability import (
                    normalize_zero_shape,
                    zero_fill_observation,
                )

                reconstructed = observation_from_dict(rows["delivered"][index])
                if n0_zero_shape is not None:
                    shape = normalize_zero_shape(list(n0_zero_shape))
                    reconstructed = zero_fill_observation(reconstructed, shape)
                if any(sensor.payload is None for sensor in reconstructed.tactile):
                    frame[side]["reason"] = (
                        "missing payload without explicit zero-fill shape"
                    )
                    continue
                for sensor in reconstructed.tactile:
                    reconstructed = reconstructed.replace_sensor(
                        replace(
                            sensor,
                            payload=prepare_n0_image(
                                sensor.payload,
                                profile=N0_LIVE_UNIVTAC_INPUT_PROFILE,
                                name=sensor.slot_id,
                            ),
                        )
                    )
                archive = observation_to_dict(reconstructed)
            else:
                archive = rows[side][index]
            obs = observation_from_dict(archive)
            key = (obs.episode_id, obs.task, obs.seed)
            if obs.step_index != index or (identity is not None and identity != key):
                raise ValueError(
                    "observation identity or dense delivery index mismatch"
                )
            identity = key
            metadata = rows.get(f"{side}_metadata", {}).get(index)
            if metadata is not None:
                evaluation = evaluation_from_metadata(obs, metadata)
                if (
                    side in ("clean", "delivered")
                    and index in dynamic_rows
                    and dynamic_rows[index].get(f"{side}_record_sha256")
                    != evaluation.delivered_record_sha256
                ):
                    raise ValueError("dynamic evidence sampled record mismatch")
            elif side in ("clean", "delivered") and index in dynamic_rows:
                raise ValueError("dynamic preview requires evaluation metadata")
            provenance = {
                item["slot_id"]: item for item in (metadata or {}).get("provenance", [])
            }
            sensors = {}
            for sensor in obs.tactile:
                # Filenames use a fixed slot allowlist, never source-controlled paths.
                if sensor.slot_id not in ("left", "right"):
                    raise ValueError("unsupported preview sensor slot")
                array = sensor.payload
                relative = None
                if array is not None:
                    if (
                        str(array.dtype) != "uint8"
                        or array.ndim != 3
                        or array.shape[2] != 3
                    ):
                        raise ValueError("preview requires raw uint8 HWC RGB")
                    relative = f"images/{index:06d}-{side}-{sensor.slot_id}.png"
                    images.append((relative, array))
                sensors[sensor.slot_id] = {
                    "present": sensor.payload_present,
                    "image": relative,
                    "sha256": array_sha256(array),
                    "shape": list(array.shape) if array is not None else None,
                    "dtype": str(array.dtype) if array is not None else None,
                    "delivery_index": sensor.delivery_index,
                    "delivery_time_s": sensor.delivery_time_s,
                    "visible_source_time_s": sensor.visible_source_time_s,
                    "frame_id": sensor.frame_id,
                    "calibration_id": sensor.calibration_id,
                    "declared_validity": sensor.declared_validity,
                    "source_metadata": provenance.get(sensor.slot_id),
                }
            frame[side] = {
                "observation_sha256": archive["sha256"],
                "identity": dict(zip(("episode_id", "task", "seed"), key, strict=True)),
                "sensors": sensors,
            }
            if side == "model_input":
                frame[side].update(
                    status="deterministic_reconstruction",
                    captured_server_tensor=False,
                    profile="n0-live-univtac-isaaclab-rgb-to-checkpoint-pil-v2",
                    zero_fill_shape=list(n0_zero_shape) if n0_zero_shape else None,
                    scope="tactile arrays before transport; not encoded tensors",
                )
        for receipt in rows["queries"].values():
            if receipt.get("observation_index") != index:
                continue
            for side in ("clean", "delivered"):
                if (
                    receipt.get(f"{side}_observation_sha256")
                    != frame[side]["observation_sha256"]
                ):
                    raise ValueError("query receipt does not bind sampled observation")
            frame["query_indices"].append(receipt["query_index"])
            frame["usage"] = "infer"
        difference = {
            "kind": "absolute_rgb_difference",
            "display_gain": 4,
            "sensors": {},
        }
        clean_obs = observation_from_dict(rows["clean"][index])
        delivered_obs = observation_from_dict(rows["delivered"][index])
        for sensor in clean_obs.tactile:
            other = delivered_obs.sensor(sensor.slot_id).payload
            if sensor.payload is None or other is None:
                difference["sensors"][sensor.slot_id] = {
                    "image": None,
                    "mae": None,
                    "status": "missing_payload",
                }
                continue
            if sensor.payload.shape != other.shape:
                raise ValueError("clean/delivered image shape mismatch")
            delta = np.abs(sensor.payload.astype(np.int16) - other.astype(np.int16))
            relative = f"images/{index:06d}-difference-{sensor.slot_id}.png"
            images.append((relative, np.clip(delta * 4, 0, 255).astype(np.uint8)))
            difference["sensors"][sensor.slot_id] = {
                "image": relative,
                "mae": float(delta.mean()),
                "status": "available",
            }
        frame["difference"] = difference
        frames.append(frame)
    document = {
        "schema": SCHEMA,
        "evidence_level": "captured_observation_delivery",
        "binding_sha256": rows["binding"].get("binding_sha256"),
        "condition": rows["binding"].get("condition"),
        "source": {
            "name": source.name,
            "size_bytes": before.st_size,
            "mtime_ns": before.st_mtime_ns,
            "binding": rows["binding"],
        },
        "sampling": {
            "mode": "fixed_discrete_indices",
            "requested_indices": list(indices),
            "available_indices": available,
            "complete_video": False,
        },
        "frames": frames,
    }
    # Refuse overwriting another preview or source artifact.
    output_dir.mkdir(parents=True, exist_ok=False)
    (output_dir / "images").mkdir()
    for relative, array in images:
        Image.fromarray(array).save(output_dir / relative)
    (output_dir / "sample.json").write_text(json.dumps(document, indent=2) + "\n")
    from robotactile.preview_html import render_preview

    (output_dir / "index.html").write_text(render_preview(document), encoding="utf-8")
    return document


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--expected-binding", type=json.loads, default={})
    parser.add_argument("--n0-live-profile", action="store_true")
    parser.add_argument("--n0-zero-shape", type=int, nargs=3)
    parser.add_argument("--indices", type=int, nargs="+", default=DEFAULT_INDICES)
    args = parser.parse_args()
    extract_preview(
        args.source,
        args.output,
        indices=tuple(args.indices),
        expected_binding=args.expected_binding,
        n0_live_profile=args.n0_live_profile,
        n0_zero_shape=tuple(args.n0_zero_shape) if args.n0_zero_shape else None,
    )


if __name__ == "__main__":
    main()
