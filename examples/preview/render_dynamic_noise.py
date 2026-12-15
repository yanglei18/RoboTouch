"""Offline kernel RGB gallery; never invokes a model, simulator, or experiment.

Run with the project Python and Pillow/numpy; pass --ffmpeg for an existing
encoder, or install imageio-ffmpeg. Optional source NPZ must explicitly contain
tactile_rgb [frames,2,H,W,3], rest_rgb [H,W,3], source_time_s and contact_active.
Use --recorded-source with its --source-receipt and --calibration-evidence for
native UniVTac/Taxim recordings; this mode verifies bindings and replays a prefix.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import subprocess
from dataclasses import replace
from html import escape
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFont, ImageOps

from robotactile.kernel.contracts import ContactPhase, array_sha256, canonical_hash
from robotactile.kernel.fixtures import make_synthetic_rest_references
from robotactile.kernel.manifests import FaultManifest
from robotactile.kernel.optical.contact_dynamics import ContactDynamics
from robotactile.kernel.optical.dynamics import dynamic_surface_mask
from robotactile.kernel.optical.stress_templates import ranked_spatial_mask
from robotactile.kernel.rest_references import ReferenceSplit, RestReferenceBundle
from robotactile.kernel.streaming.session import StreamingFaultSession
from robotactile.noise_baseline import require_baseline_contract
from robotactile.noise_contract import materialize_noise_contract
from robotactile.observations import OpticalSensor, optical_record

REPO = Path(__file__).resolve().parents[2]
DEFAULT_CONTRACT = REPO / "examples/protocols/mechanism_driven_v5_response_v2.json"
SLOTS = ("left", "right")
FONT = ImageFont.load_default(size=19)
SMALL = ImageFont.load_default(size=15)
SIZE = (1080, 580)


def file_sha256(path):
    digest = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def load_recorded_source(
    source_path: Path,
    receipt_path: Path,
    calibration_evidence_path: Path,
    *,
    active_frames: int,
    source_hz: float,
) -> dict:
    """Verify and retain a native recorded prefix, without resampling or synthesis."""
    if active_frames < 1 or not np.isfinite(source_hz) or source_hz <= 0:
        raise ValueError("positive active_frames and finite source_hz required")
    source_path, receipt_path, calibration_evidence_path = (
        Path(p).resolve()
        for p in (source_path, receipt_path, calibration_evidence_path)
    )
    evidence = json.loads(calibration_evidence_path.read_text())
    binding = evidence["source"]
    source_hash, receipt_hash = file_sha256(source_path), file_sha256(receipt_path)
    for actual, expected_path, actual_hash, expected_hash in (
        (source_path, binding["path"], source_hash, binding["sha256"]),
        (receipt_path, binding["receipt"], receipt_hash, binding["receipt_sha256"]),
    ):
        if actual != Path(expected_path).resolve() or actual_hash != expected_hash:
            raise ValueError("recorded source/receipt path or sha256 binding mismatch")
    receipt = json.loads(receipt_path.read_text())
    spec = receipt["spec"]
    if spec["artifact_sha256"] != source_hash:
        raise ValueError("receipt artifact sha256 mismatch")
    needed = {
        "tactile_rgb",
        "optical_reference_rgb",
        "depth_phase_code",
        "wrist_rgb",
        "proprio",
        "source_time_s",
        "delivery_time_s",
        "source_step",
    }
    if not needed <= set(spec["arrays"]):
        raise ValueError("receipt must bind every required recorded array")
    source = {}
    with np.load(source_path, allow_pickle=False) as archive:
        for key, descriptor in spec["arrays"].items():
            value = archive[key]
            if (
                list(value.shape) != descriptor["shape"]
                or str(value.dtype) != descriptor["dtype"]
                or array_sha256(value) != descriptor["sha256"]
            ):
                raise ValueError(f"recorded array shape/dtype/sha256 mismatch: {key}")
            if key in needed:
                source[key] = value
    rgb = source["tactile_rgb"]
    available, retained = len(rgb), active_frames + 1
    if available < retained:
        raise ValueError(
            f"recorded source too short: {available} available, {retained} required; no looping"
        )
    if (
        rgb.ndim != 5
        or rgb.shape[1] != 2
        or rgb.shape[-1] != 3
        or rgb.dtype != np.uint8
    ):
        raise ValueError("recorded tactile_rgb must be native uint8 [frames,2,H,W,3]")
    if source["optical_reference_rgb"].shape != rgb.shape[1:]:
        raise ValueError("recorded rest shape mismatch")
    times, deliveries, steps = (
        source[k] for k in ("source_time_s", "delivery_time_s", "source_step")
    )
    if (
        times.shape != (available,)
        or deliveries.shape != times.shape
        or not np.isfinite(times).all()
        or not np.isfinite(deliveries).all()
        or not np.allclose(np.diff(times), 1 / source_hz, rtol=0, atol=1e-9)
        or not np.allclose(deliveries, times, rtol=0, atol=1e-9)
    ):
        raise ValueError(
            "recorded source/delivery clocks must be synchronous and match source_hz"
        )
    if (
        steps.shape != times.shape
        or not np.issubdtype(steps.dtype, np.integer)
        or len(steps) < 2
        or steps[1] <= steps[0]
        or not np.all(np.diff(steps) == steps[1] - steps[0])
    ):
        raise ValueError(
            "recorded native source steps must be continuous with constant positive stride"
        )
    phases = source["depth_phase_code"]
    if phases.shape != (available, 2) or not np.isin(phases, [0, 2, 3]).all():
        raise ValueError("unsupported recorded depth phase codes or shape")
    if any(len(source[k]) != available for k in ("wrist_rgb", "proprio")):
        raise ValueError("recorded vision/proprio length mismatch")
    spatial = evidence["historical_spatial_calibration"]
    if file_sha256(Path(spatial["path"])) != spatial["sha256"]:
        raise ValueError("historical spatial calibration sha256 mismatch")
    calibration = spatial["value"]

    # Bind the extracted value as well as its historical file hash.
    def contains_calibration(value):
        if isinstance(value, dict):
            return value.get("spatial_calibration") == calibration or any(
                contains_calibration(v) for v in value.values()
            )
        return isinstance(value, list) and any(contains_calibration(v) for v in value)

    if not contains_calibration(json.loads(Path(spatial["path"]).read_text())):
        raise ValueError(
            "historical spatial calibration value is not bound to its file"
        )
    sensor_calibration = canonical_hash(receipt["binding"]["renderer_and_asset_sha256"])
    rest = RestReferenceBundle(
        reference_id="preview-lift-bottle-taxim-zero-indentation-counterfactual",
        dataset_split=ReferenceSplit.SYNTHETIC_DEVELOPMENT,
        split_manifest_sha256=receipt_hash,
        source_artifact_sha256=source_hash,
        no_contact_predicate_id="source-receipt-zero-indentation-renderer-construction-not-observed-rest",
        no_contact_validation_sha256=receipt_hash,
        no_contact_verified=True,
        qualified_record_ids={s: f"counterfactual-zero-indentation-{s}" for s in SLOTS},
        calibration_sha256={s: sensor_calibration for s in SLOTS},
        payloads={s: source["optical_reference_rgb"][j] for j, s in enumerate(SLOTS)},
    )
    if rest.sha256 != evidence["rest"]["sha256"]:
        raise ValueError("recorded counterfactual rest sha256 mismatch")
    sensors = {
        s: OpticalSensor(
            f"recorded-taxim-{s}",
            f"{s}-frame",
            "taxim-source-calibration",
            sensor_calibration,
        )
        for s in SLOTS
    }
    records = tuple(
        optical_record(
            episode_id=f"offline-recorded-{spec['task']}-clean-{spec['raw_episode_id']}",
            task=spec["task"],
            seed=int(spec["raw_episode_id"]),
            index=i,
            time_s=float(times[i]),
            tactile={s: rgb[i, j] for j, s in enumerate(SLOTS)},
            sensors=sensors,
            phases={
                s: ContactPhase.FREE if phases[i, j] == 0 else ContactPhase.SUSTAINED
                for j, s in enumerate(SLOTS)
            },
            vision={"wrist": source["wrist_rgb"][i]},
            proprio=source["proprio"][i],
        )
        for i in range(retained)
    )
    metadata = dict(
        evidence_tier="recorded_simulator_offline_replay",
        task=spec["task"],
        replay_record_seed=int(spec["raw_episode_id"]),
        original_simulation_seed=None,
        seed_semantics="raw episode number used only as offline record identity; native seed is not attested",
        raw_episode_id=spec["raw_episode_id"],
        source=dict(
            path=str(source_path),
            sha256=source_hash,
            receipt=str(receipt_path),
            receipt_sha256=receipt_hash,
        ),
        calibration_evidence=dict(
            path=str(calibration_evidence_path),
            sha256=file_sha256(calibration_evidence_path),
        ),
        historical_spatial_calibration=spatial,
        available_frames=available,
        retained_frames=retained,
        prefix_only=True,
        native_source_step_start=int(steps[0]),
        native_source_step_end=int(steps[retained - 1]),
        native_source_step_stride=int(steps[1] - steps[0]),
        available_native_source_step_end=int(steps[-1]),
        source_time_range_s=[float(times[0]), float(times[retained - 1])],
        available_source_time_range_s=[float(times[0]), float(times[-1])],
        source_clock="native recorded source_time_s; synchronous delivery_time_s",
        source_hz=source_hz,
        playback_speed=1,
        interpolation=False,
        looping=False,
        source_rgb_sha256=array_sha256(rgb),
        retained_rgb_sha256=array_sha256(rgb[:retained]),
        rest_kind="official_calibration_zero_indentation_counterfactual_not_measured_no_contact",
        source_kind="RECORDED UniVTac/Taxim simulator; not a physical sensor recording",
        phase_semantics="per-slot: 0 FREE; 2/3 SUSTAINED; 3 local unloading is not global release",
    )
    return dict(
        records=records,
        rest=rest,
        calibration=calibration,
        times=times[:retained].copy(),
        metadata=metadata,
    )


def write_json(path, value):
    path.write_text(json.dumps(value, indent=2) + "\n")


def synthetic_source(n, hz):
    y, x = np.mgrid[:192, :256]
    base = np.full((192, 256, 3), 102, dtype=np.uint8)
    frames, active = [], []
    for i in range(n):
        # Exact pixel translations preserve the shape under uint8 quantization.
        # The source moves at 60 px/s at 60Hz, reverses, stops, then releases;
        # pixel speed is an engineering illustration, not calibrated shear.
        onset = max(1, round((n - 1) * 0.05))
        travel = min(150, max(2, round((n - 1) * 0.25)))
        release = min(n - 1, onset + 3 * travel)
        offset = i - onset
        shift = max(0, offset) if offset <= travel else max(0, 2 * travel - offset)
        contact = onset <= i < release
        active.append(contact)
        pair = []
        for j in range(2):
            cx, cy = 65 + 15 * j + shift, 90 + 8 * j
            bump = (
                100 * np.exp(-((x - cx) ** 2 / 130 + (y - cy) ** 2 / 100))
                if contact
                else np.zeros_like(x)
            )
            pair.append(
                np.rint(
                    np.clip(base + bump[..., None] * [1, 0.7, 0.45], 0, 255)
                ).astype(np.uint8)
            )
        frames.append(pair)
    return np.asarray(frames), base, np.arange(n) / hz, np.asarray(active)


def make_records(rgb, base, times, active, seed, *, reference_id="offline-visible-v4-rest"):
    rest = replace(
        make_synthetic_rest_references(),
        reference_id=reference_id,
        payloads={slot: base for slot in SLOTS},
    )
    sensors = {
        slot: OpticalSensor(
            "SYNTHETIC:" + slot,
            slot + "_raw",
            "calibration-v1",
            rest.calibration_sha256[slot],
        )
        for slot in SLOTS
    }
    records = [
        optical_record(
            episode_id="OFFLINE-KERNEL-PREVIEW",
            task="synthetic_contact_motion_release",
            seed=seed,
            index=i,
            time_s=float(times[i]),
            tactile={s: rgb[i, j] for j, s in enumerate(SLOTS)},
            sensors=sensors,
            phases={
                s: ContactPhase.SUSTAINED if active[i] else ContactPhase.FREE
                for s in SLOTS
            },
            vision={},
            proprio=np.zeros(9, dtype=np.float32),
        )
        for i in range(len(rgb))
    ]
    return records, rest


class Video:
    def __init__(self, path, ffmpeg, fps):
        self.path, self.ffmpeg, self.frames = path, ffmpeg, 0
        self.log = path.with_suffix(".encode.log").open("wb")
        self.process = subprocess.Popen(
            [
                ffmpeg,
                "-nostdin",
                "-n",
                "-v",
                "warning",
                "-f",
                "rawvideo",
                "-pixel_format",
                "rgb24",
                "-video_size",
                f"{SIZE[0]}x{SIZE[1]}",
                "-framerate",
                str(fps),
                "-i",
                "pipe:0",
                "-an",
                "-c:v",
                "libx264",
                "-threads",
                "2",
                "-preset",
                "fast",
                "-crf",
                "18",
                "-pix_fmt",
                "yuv420p",
                "-movflags",
                "+faststart",
                str(path),
            ],
            stdin=subprocess.PIPE,
            stderr=self.log,
        )

    def append(self, frame):
        self.process.stdin.write(frame.tobytes())
        self.frames += 1

    def close(self):
        self.process.stdin.close()
        code = self.process.wait(timeout=60)
        self.log.close()
        if code:
            raise RuntimeError(f"encoder failed: {self.path}")
        decoded = 0
        with subprocess.Popen(
            [
                self.ffmpeg,
                "-nostdin",
                "-v",
                "error",
                "-i",
                str(self.path),
                "-f",
                "rawvideo",
                "-pix_fmt",
                "rgb24",
                "-",
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        ) as decoder:
            while chunk := decoder.stdout.read(1024 * 1024):
                decoded += len(chunk)
            errors = decoder.stderr.read()
            if decoder.wait(timeout=60) or errors:
                raise RuntimeError(f"decode failed: {errors.decode()}")
        if decoded != self.frames * SIZE[0] * SIZE[1] * 3:
            raise RuntimeError("decoded video frame count mismatch")
        return dict(
            encoded_frames=self.frames,
            decoded_frames=self.frames,
            full_decode_passed=True,
            sha256=hashlib.sha256(self.path.read_bytes()).hexdigest(),
        )


def canvas(title, index, hz, panels, note="", source_metadata=None, *, provided=False):
    im = Image.new("RGB", SIZE, "#101b29")
    draw = ImageDraw.Draw(im)
    draw.text((18, 12), title, font=FONT, fill="#eff6ff")
    draw.text(
        (18, 43),
        (
            f"RECORDED UniVTac/Taxim | OFFLINE (no inference) | {hz:g}Hz | native step "
            f"{source_metadata['native_source_step_start'] + index * source_metadata['native_source_step_stride']} | frame {index}"
            if source_metadata
            else f"OFFLINE / {'PROVIDED ARRAYS' if provided else 'SYNTHETIC'} | no model inference | frame {index} | t={index / hz:.3f}s"
        ),
        font=SMALL,
        fill="#bdd0e4",
    )
    for j, (label, payload, info) in enumerate(panels):
        x, y = 18 + 532 * (j % 2), 80 + 237 * (j // 2)
        draw.text((x, y), label, font=SMALL, fill="#eff6ff")
        if payload is None:
            payload = np.zeros((192, 256, 3), np.uint8)
        im.paste(
            ImageOps.contain(
                Image.fromarray(payload), (384, 192), Image.Resampling.NEAREST
            ),
            (x, y + 23),
        )
        draw.text((x, y + 218), info, font=SMALL, fill="#ffd181")
    draw.text((18, 556), note[:128], font=SMALL, fill="#bdd0e4")
    return im


def record_panels(labels_records):
    panels = []
    for label, record in labels_records:
        for slot in SLOTS:
            source = record.provenance_for(slot).source_index
            age = None if source is None else record.observation.step_index - source
            panels.append(
                (
                    f"{label}: {slot}",
                    record.observation.sensor(slot).payload,
                    f"source={source} / age={age} frames",
                )
            )
    return panels


def old_manifest(manifest):
    params = dict(
        sample_period_s=manifest.parameters["sample_period_s"],
        dynamic_profile="mechanism_driven_v3",
    )
    if manifest.operator_id.startswith("F3_"):
        params.update(
            rest_reference_sha256=manifest.parameters["rest_reference_sha256"],
            spatial_calibration=manifest.parameters["spatial_calibration"],
            f3_intensity_variant="pronounced_boundary_v1",
        )
    else:
        params["temporal_schedule"] = "window_to_end_v1"
    return FaultManifest(
        manifest.operator_id,
        5,
        manifest.operator_seed,
        manifest.start_index,
        manifest.stop_index,
        SLOTS,
        manifest.observability,
        params,
        severity_registry="optical_contact_stress_v2",
    )


def trusted_motion_fixture():
    """Analytic recipe of test_physical_optical_v3.fixture, without gate overrides.

    Original 0.04px/0.025s motion is evaluated at physical times, so sampling at
    60Hz changes sampling density, not motion speed or reliability thresholds.
    """
    baseline = np.full((96, 96, 3), 0.4)
    y, x = np.indices(baseline.shape[:2])

    def field(shift):
        bump = 0.22 * np.exp(-((x - 47 - shift) ** 2 + (y - 47) ** 2) / 18)
        return baseline + bump[..., None]

    return baseline, np.ones(baseline.shape[:2], bool), field


def render_recorded_f3_masks(out, trajectory, records, ffmpeg, hz, stride, metadata):
    """Reconstruct diagnostic masks from the same recorded RGB sessions' state."""
    video = Video(out / "F3-recorded-mask-comparison.mp4", ffmpeg, hz / stride)
    metrics = {
        label: {
            s: dict(reliable_frames=0, max_added_pixels=0, max_bend_norm=0.0)
            for s in SLOTS
        }
        for label in ("old", "new")
    }
    for i, row in enumerate(trajectory):
        panels = []
        for label in ("old", "new"):
            for slot in SLOTS:
                shape = records[i].observation.sensor(slot).payload.shape
                colors = np.full(shape, 230, np.uint8)
                opt = row[label].get("slots", {}).get(slot, {}).get("optical", {})
                state = opt.get("state")
                added, reliable = 0, bool(opt.get("motion_reliable", False))
                if state is not None:
                    mask = dynamic_surface_mask(shape, state, state["area_fraction"])
                    core = ranked_spatial_mask(
                        shape,
                        tuple(state["center_xy"]),
                        state["area_fraction"],
                        slope=state["baseline_slope"],
                    )
                    if not np.all(mask[core]):
                        raise RuntimeError(
                            "recorded F3 permanent core retention failed"
                        )
                    added = int(np.count_nonzero(mask & ~core))
                    colors[core], colors[mask & ~core] = [32, 80, 128], [239, 127, 35]
                    metrics[label][slot]["max_bend_norm"] = max(
                        metrics[label][slot]["max_bend_norm"],
                        float(np.linalg.norm(state["bend"])),
                    )
                metrics[label][slot]["reliable_frames"] += int(reliable)
                metrics[label][slot]["max_added_pixels"] = max(
                    metrics[label][slot]["max_added_pixels"], added
                )
                panels.append(
                    (
                        f"{label.upper()}: {slot} DIAGNOSTIC MASK",
                        colors,
                        f"reliable={reliable} | added={added} px",
                    )
                )
        if i % stride == 0:
            video.append(
                canvas(
                    "F3 SAME RECORDED INPUT: OLD vs NEW MASK",
                    i,
                    hz,
                    panels,
                    "Blue core / orange boundary; diagnostic colors NOT model input; motion gates unchanged",
                    metadata,
                )
            )
    decoded = video.close()
    write_json(
        out / "F3-recorded-mask-measurements.json",
        dict(
            evidence_tier="recorded_simulator_offline_replay",
            actual_model_input=False,
            metrics=metrics,
            decode=decoded,
            source=metadata,
            limitation="No reliable motion evidence means no activated deformation claim; gates are never relaxed.",
        ),
    )
    return metrics, decoded


def render_f3_fixture(
    out, old, new, ffmpeg, hz, stride,
    versions=("mechanism_driven_v3", "mechanism_driven_v4"),
):
    baseline, support, field = trusted_motion_fixture()
    trackers = [ContactDynamics(), ContactDynamics()]
    core = ranked_spatial_mask(baseline.shape, (0.5, 0.5), 0.85, slope=0)
    times = np.arange(round(6 * hz) + 1) / hz
    positions = np.where(
        times <= 2, times * 1.6, np.where(times <= 4, (4 - times) * 1.6, 0)
    )
    video = Video(out / "F3-old-new-trusted-motion.mp4", ffmpeg, hz / stride)
    trajectory, sources, masks_saved = [], [], []
    for i, position in enumerate(positions):
        rgb = field(float(position))
        time = float(times[i])
        masks, states, diagnostics = [], [], []
        for m, tracker in zip((old, new), trackers, strict=True):
            state, diag = tracker.update(
                m, "left", rgb, baseline, support, ContactPhase.SUSTAINED, time
            )
            mask = dynamic_surface_mask(rgb.shape, state, state["area_fraction"])
            if not np.all(mask[core]):
                raise RuntimeError("F3 core retention failed")
            masks.append(mask)
            states.append(state)
            diagnostics.append(diag)
        trajectory.append(
            dict(
                index=i,
                source_time_s=time,
                position_px=float(position),
                states=states,
                diagnostics=diagnostics,
                added_pixels=[int(np.count_nonzero(m & ~core)) for m in masks],
            )
        )
        sources.append(rgb)
        masks_saved.append(masks)
        if i % stride == 0:
            panels = [
                (
                    "Trusted float fixture (display uint8)",
                    np.rint(rgb * 255).astype(np.uint8),
                    "motion / reverse / stop; analytic 1.6px/s fixture",
                )
            ]
            for label, mask, diag in zip(
                ("Comparison mask", "Selected mask"),
                masks,
                diagnostics,
                strict=True,
            ):
                panel = np.full(rgb.shape, 230, np.uint8)
                panel[core] = [32, 80, 128]
                panel[mask & ~core] = [239, 127, 35]
                panels.append(
                    (
                        label,
                        panel,
                        f"reliable={diag['motion_reliable']} | added={np.count_nonzero(mask & ~core)} px",
                    )
                )
            frame = canvas(
                "F3 SAME-INPUT DIRECT KERNEL MASK COMPARISON",
                i,
                hz,
                panels,
                "Blue permanent core / orange attached boundary; masks only, no gate override or RGB interpolation",
            )
            video.append(frame)
            if i in (0, round(2 * hz), round(3 * hz), round(4 * hz), round(6 * hz)):
                frame.save(out / f"F3-motion-{i:03d}.png")
    decoded = video.close()
    metrics = {}
    keys = (("old_v3_pronounced", "new_v4_attached")
            if tuple(versions) == ("mechanism_driven_v3", "mechanism_driven_v4")
            else ("old", "new"))
    for j, label in enumerate(keys):
        metrics[label] = dict(
            reliable_frames=sum(
                bool(r["diagnostics"][j]["motion_reliable"]) for r in trajectory
            ),
            max_added_pixels=max(r["added_pixels"][j] for r in trajectory),
            max_bend_norm=max(
                float(np.linalg.norm(r["states"][j]["bend"])) for r in trajectory
            ),
        )
    if min(m["reliable_frames"] for m in metrics.values()) == 0:
        raise RuntimeError("trusted F3 fixture did not activate motion gates")
    np.savez_compressed(
        out / "F3-trusted-float-fixture.npz",
        input_rgb=sources,
        masks=masks_saved,
        core=core,
    )
    write_json(
        out / "F3-motion-measurements.json",
        dict(
            evidence_tier="synthetic_direct_kernel_float_fixture",
            versions=list(versions),
            actual_model_input=False,
            source_hz=hz,
            output_fps=hz / stride,
            playback_speed=1,
            metrics=metrics,
            trajectory=trajectory,
            decode=decoded,
        ),
    )
    return metrics, decoded


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--contract",
        type=Path,
        default=DEFAULT_CONTRACT,
        help="Use the default RobTouch protocol unless a historical JSON file "
             "is supplied for offline replay.",
    )
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--comparison-contract", type=Path,
                        help="Optional offline comparison in place of the built-in reference")
    source_group = parser.add_mutually_exclusive_group()
    source_group.add_argument("--source-npz", type=Path)
    source_group.add_argument("--recorded-source", type=Path)
    parser.add_argument("--source-receipt", type=Path)
    parser.add_argument("--calibration-evidence", type=Path)
    parser.add_argument("--active-frames", type=int, default=600)
    parser.add_argument("--source-hz", type=float, default=60)
    parser.add_argument("--display-stride", type=int, default=3)
    parser.add_argument("--seed", type=int, default=17)
    parser.add_argument("--ffmpeg")
    args = parser.parse_args()
    contract = json.loads(args.contract.read_text())
    uses_default = args.contract.resolve() == DEFAULT_CONTRACT.resolve()
    if uses_default:
        require_baseline_contract(contract)
    onset = contract["fault_timing"]["start_index"]
    display_name = "RobTouch default" if uses_default else "Selected protocol"
    template_label = f"{display_name} / S{contract['severity_level']} / onset {onset}"
    # Keep the archive identifier in provenance, separate from gallery captions.
    profile = (
        DEFAULT_CONTRACT.stem.removeprefix("mechanism_driven_").replace("_", "-")
        if uses_default else args.contract.stem
    )
    if args.recorded_source and not (args.source_receipt and args.calibration_evidence):
        parser.error(
            "--recorded-source requires --source-receipt and --calibration-evidence"
        )
    if not args.recorded_source and (args.source_receipt or args.calibration_evidence):
        parser.error("receipt/calibration evidence require --recorded-source")
    if args.source_hz <= 0 or args.display_stride < 1 or args.active_frames < 1:
        parser.error("positive clocks, stride and window required")
    if args.output.exists() and any(args.output.iterdir()):
        parser.error(
            "output directory must be new or empty; previews never overwrite existing artifacts"
        )
    ffmpeg = args.ffmpeg or shutil.which("ffmpeg")
    if ffmpeg is None:
        import imageio_ffmpeg

        ffmpeg = imageio_ffmpeg.get_ffmpeg_exe()
    args.output.mkdir(parents=True, exist_ok=True)
    n = args.active_frames + 1
    source_metadata = None
    if args.recorded_source:
        loaded = load_recorded_source(
            args.recorded_source,
            args.source_receipt,
            args.calibration_evidence,
            active_frames=args.active_frames,
            source_hz=args.source_hz,
        )
        records, rest, calibration, times, source_metadata = (
            loaded[k] for k in ("records", "rest", "calibration", "times", "metadata")
        )
    elif args.source_npz:
        with np.load(args.source_npz, allow_pickle=False) as source:
            rgb, base, times, active = (
                source[k]
                for k in ("tactile_rgb", "rest_rgb", "source_time_s", "contact_active")
            )
        if len(rgb) != n or not np.allclose(np.diff(times), 1 / args.source_hz):
            parser.error(
                "source length/cadence must match the explicit planned dense window"
            )
    else:
        rgb, base, times, active = synthetic_source(n, args.source_hz)
    if not args.recorded_source:
        records, rest = make_records(
            rgb, base, times, active, args.seed,
            reference_id="offline-visible-v4-rest"
            if contract.get("formal_profile") == "mechanism_driven_v4"
            else "offline-preview-rest",
        )
        np.savez_compressed(
            args.output / "source.npz",
            tactile_rgb=rgb,
            rest_rgb=base,
            source_time_s=times,
            contact_active=active,
        )
        calibration = dict(
            version="frozen_contact_scar_v1",
            source_sha256=hashlib.sha256(rgb.tobytes()).hexdigest(),
            slots={
                s: dict(
                    center_xy=[0.5, 0.5], slope=0.0, area_fractions=[0.3, 0.6, 0.85]
                )
                for s in SLOTS
            },
        )
    manifests = materialize_noise_contract(
        contract,
        observation_horizon=n,
        sample_period_s=1 / args.source_hz,
        operator_seed=args.seed,
        sensor_slots=SLOTS,
        rest_reference_sha256=rest.sha256,
        spatial_calibration=calibration,
    )
    if len(manifests) != 15:
        raise RuntimeError("expected Clean plus fourteen registered conditions")
    comparison_contract = None
    old_manifests = None
    if args.comparison_contract:
        comparison_contract = json.loads(args.comparison_contract.read_text())
        old_manifests = materialize_noise_contract(
            comparison_contract, observation_horizon=n, sample_period_s=1 / args.source_hz,
            operator_seed=args.seed, sensor_slots=SLOTS, rest_reference_sha256=rest.sha256,
            spatial_calibration=calibration,
        )
        if set(old_manifests) != set(manifests):
            raise ValueError("comparison contracts must declare the same conditions")
    version_names = (
        args.comparison_contract.stem if comparison_contract else "mechanism_driven_v3",
        profile,
    )
    measurements, decode, thumbnails = {}, {}, []
    for label, manifest in manifests.items():
        session = StreamingFaultSession(manifest, rest) if manifest else None
        video = Video(
            args.output / f"{label}.mp4", ffmpeg, args.source_hz / args.display_stride
        )
        trajectory = []
        sample_frame = None
        for i, record in enumerate(records):
            delivered = session.deliver_one(record) if session else record
            row = dict(index=i, source_time_s=float(times[i]), slots={})
            for slot in SLOTS:
                sensor, provenance = (
                    delivered.observation.sensor(slot),
                    delivered.provenance_for(slot),
                )
                delta = (
                    None
                    if sensor.payload is None
                    else float(
                        np.abs(
                            sensor.payload.astype(float)
                            - record.observation.sensor(slot).payload
                        ).mean()
                    )
                )
                row["slots"][slot] = dict(
                    source_index=provenance.source_index,
                    payload_present=sensor.payload_present,
                    actual_source_age_frames=None
                    if provenance.source_index is None
                    else i - provenance.source_index,
                    mean_abs_rgb_delta=delta,
                )
            row["kernel_diagnostics"] = session.last_diagnostics if session else {}
            trajectory.append(row)
            if i % args.display_stride == 0:
                frame = canvas(
                    f"{label} | {template_label} | CLEAN vs DELIVERED KERNEL RGB",
                    i,
                    args.source_hz,
                    record_panels((("Clean", record), (label, delivered))),
                    "Absent payload shown black for preview; this is not a policy zero-fill or encoder witness",
                    source_metadata,
                    provided=args.source_npz is not None,
                )
                video.append(frame)
                if abs(i - args.active_frames // 2) < args.display_stride:
                    sample_frame = frame
        decode[label] = video.close()
        measurements[label] = dict(
            manifest=None if manifest is None else manifest.to_dict(),
            trajectory=trajectory,
            processed_frames=len(records),
            full_decode=decode[label],
        )
        write_json(args.output / f"{label}.measurements.json", measurements[label])
        sample_frame.save(args.output / f"{label}.png")
        thumbnails.append(sample_frame.resize((540, 290)))
        print(f"rendered {label}: {video.frames} decoded frames", flush=True)
    comparison_codes = [label.split("-")[0] for label in manifests if label != "Clean"] if old_manifests else ["F3", "T1", "T3"]
    video_codes = {"F3", "F5", "C2", "T1", "T3"} if old_manifests else {"F3", "T1", "T3"}
    for code in comparison_codes:
        new = manifests[code + "-s5"]
        old = old_manifests[code + "-s5"] if old_manifests else old_manifest(new)
        sessions = [StreamingFaultSession(old, rest), StreamingFaultSession(new, rest)]
        suffix = "source-map" if code.startswith("T") else "RGB"
        video = Video(
            args.output / f"{code}-old-new-{suffix}.mp4",
            ffmpeg,
            args.source_hz / args.display_stride,
        ) if code in video_codes else None
        trajectory = []
        for i, record in enumerate(records):
            pair = [s.deliver_one(record) for s in sessions]
            trajectory.append(
                dict(
                    index=i,
                    old=sessions[0].last_diagnostics,
                    new=sessions[1].last_diagnostics,
                )
            )
            if video is not None and i % args.display_stride == 0:
                video.append(
                    canvas(
                        f"{code}: comparison vs {display_name}",
                        i,
                        args.source_hz,
                        record_panels(zip(("Comparison", "Selected"), pair, strict=True)),
                        f"Same dense source, active window={args.active_frames}; actual delivered source indices shown",
                        source_metadata,
                        provided=args.source_npz is not None,
                    )
                )
        if video is not None:
            decode[code + "-comparison"] = video.close()
        write_json(
            args.output / f"{code}-comparison.json",
            dict(
                old_manifest=old.to_dict(),
                new_manifest=new.to_dict(),
                versions=list(version_names),
                trajectory=trajectory,
            ),
        )
        if code == "F3" and args.recorded_source:
            f3_metrics, decode["F3-mask-comparison"] = render_recorded_f3_masks(
                args.output,
                trajectory,
                records,
                ffmpeg,
                args.source_hz,
                args.display_stride,
                source_metadata,
            )
    if not args.recorded_source:
        f3_metrics, decode["F3-mask-comparison"] = render_f3_fixture(
            args.output,
            old_manifests["F3-s5"] if old_manifests else old_manifest(manifests["F3-s5"]),
            manifests["F3-s5"],
            ffmpeg,
            args.source_hz,
            args.display_stride,
            version_names,
        )
    sheet = Image.new("RGB", (3 * 540, 5 * 290), "#101b29")
    for j, thumb in enumerate(thumbnails):
        sheet.paste(thumb, ((j % 3) * 540, (j // 3) * 290))
    sheet.save(args.output / "contact-sheet.png")
    # Composite the already decoded condition videos, without rerunning kernels.
    overview_path = args.output / "all14-overview.mp4"
    command = [ffmpeg, "-nostdin", "-n", "-v", "error", "-filter_complex_threads", "1"]
    for label in manifests:
        command += ["-i", str(args.output / f"{label}.mp4")]
    filters = [
        f"[{j}:v]scale=360:194:force_original_aspect_ratio=decrease,pad=360:194[v{j}]"
        for j in range(len(manifests))
    ]
    layout = "|".join(
        f"{(j % 3) * 360}_{(j // 3) * 194}" for j in range(len(manifests))
    )
    filters.append(
        "".join(f"[v{j}]" for j in range(len(manifests)))
        + f"xstack=inputs={len(manifests)}:layout={layout}[overview]"
    )
    command += [
        "-filter_complex",
        ";".join(filters),
        "-map",
        "[overview]",
        "-an",
        "-c:v",
        "libx264",
        "-threads",
        "2",
        "-preset",
        "fast",
        "-crf",
        "18",
        "-pix_fmt",
        "yuv420p",
        "-movflags",
        "+faststart",
        str(overview_path),
    ]
    subprocess.run(command, check=True, capture_output=True)
    count = 0
    with subprocess.Popen(
        [
            ffmpeg,
            "-nostdin",
            "-v",
            "error",
            "-i",
            str(overview_path),
            "-f",
            "rawvideo",
            "-pix_fmt",
            "rgb24",
            "-",
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    ) as decoder:
        while chunk := decoder.stdout.read(1024 * 1024):
            count += len(chunk)
        errors = decoder.stderr.read()
        if decoder.wait(timeout=60) or errors:
            raise RuntimeError("overview full decode failed")
    overview_frames = decode["Clean"]["decoded_frames"]
    if count != overview_frames * 1080 * 970 * 3:
        raise RuntimeError("overview decoded frame count mismatch")
    decode["overview"] = dict(
        decoded_frames=overview_frames,
        full_decode_passed=True,
        sha256=hashlib.sha256(overview_path.read_bytes()).hexdigest(),
    )
    links = "\n".join(
        f'<h2>{label}</h2><video controls preload="metadata" src="{label}.mp4" width="810"></video>'
        for label in manifests
    )
    comparisons = "\n".join(
        f'<h2>{code} old/new comparison</h2><video controls preload="metadata" src="{name}.mp4" width="810"></video>'
        for code, name in (
            (
                "F3 diagnostic mask",
                "F3-recorded-mask-comparison"
                if args.recorded_source
                else "F3-old-new-trusted-motion",
            ),
            ("F3 actual uint8 RGB", "F3-old-new-RGB"),
            ("T1", "T1-old-new-source-map"),
            ("T3", "T3-old-new-source-map"),
        ) + ((("F5", "F5-old-new-RGB"), ("C2", "C2-old-new-RGB")) if old_manifests else ())
    )
    (args.output / "index.html").write_text(
        '<!doctype html><meta charset="utf-8"><title>Offline noise preview</title>'
        "<style>body{background:#101b29;color:#eff6ff;font:18px sans-serif;margin:30px}video{max-width:100%}</style>"
        + (
            "<h1>RECORDED UniVTac/Taxim: Clean + all 14 noises</h1>"
            f"<p>OFFLINE (no inference). Native {args.source_hz:g} Hz, steps "
            f"{source_metadata['native_source_step_start']}–{source_metadata['native_source_step_end']}. "
            "Raw simulator RGB; diagnostic masks are not model inputs. Rest is a zero-indentation "
            "counterfactual, not measured no-contact. See provenance.json for source paths and hashes.</p>"
            if args.recorded_source
            else "<h1>Offline supplied arrays: Clean + all 14 noises</h1>"
            if args.source_npz
            else "<h1>Offline synthetic kernel preview: Clean + all 14 noises</h1>"
        )
        + f"<p>{escape(template_label)}. See provenance.json for protocol identities and hashes.</p>"
        + ("<p>The F3 mask comparison uses a separate synthetic motion fixture.</p>"
           if not args.recorded_source else "")
        + "<p>No model inference, actual encoder capture, robot, rollout, or formal SR evidence. "
        "All videos use the explicit source cadence and real-time playback.</p>"
        '<h2>Clean + all fourteen noise overview</h2><video controls preload="metadata" src="all14-overview.mp4" width="1080"></video>'
        + comparisons
        + links
    )
    write_json(
        args.output / "provenance.json",
        dict(
            evidence_tier="synthetic_offline_kernel_preview"
            if args.source_npz is None
            else "provided_arrays_offline_kernel_preview",
            actual_model_input=False,
            formal_results_added=0,
            experiment_launches=0,
            source_hz=args.source_hz,
            source_frames=n,
            active_frames=args.active_frames,
            onset=onset,
            template=f"{profile} / S{contract['severity_level']} / start_index={onset}",
            source_canonical_id=contract.get("source_canonical_id"),
            operator_seed=args.seed,
            display_stride=args.display_stride,
            display_fps=args.source_hz / args.display_stride,
            source_sha256=source_metadata["retained_rgb_sha256"]
            if source_metadata
            else hashlib.sha256(rgb.tobytes()).hexdigest(),
            rest_sha256=rest.sha256,
            contract_sha256=canonical_hash(contract),
            comparison_contract_sha256=canonical_hash(comparison_contract) if comparison_contract else None,
            comparison_versions=list(version_names),
            input_source=(
                str(args.recorded_source)
                if args.recorded_source
                else str(args.source_npz)
                if args.source_npz
                else "fresh analytic integer-pixel translation, reverse, stop and release"
            ),
            synthetic_source_motion=None
            if source_metadata or args.source_npz
            else "1 pixel/dense frame; 60 px/s at 60Hz; not calibrated shear",
            spatial_calibration_evidence=source_metadata[
                "historical_spatial_calibration"
            ]
            if source_metadata
            else "synthetic normalized template, not measured physical calibration",
            decode=decode,
            f3_metrics=f3_metrics,
            generator_sha256=hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
        )
        | (source_metadata or {}),
    )
    print(
        json.dumps(
            dict(
                output=str(args.output),
                videos=len(decode),
                all_full_decode_passed=True,
                f3_metrics=f3_metrics,
            )
        ),
        flush=True,
    )


if __name__ == "__main__":
    main()
