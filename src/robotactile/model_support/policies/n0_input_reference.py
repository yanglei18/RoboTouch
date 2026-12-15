"""Offline N0 observed tactile reconstruction; no policy, RPC or rollout replay.

The caller pins the serving profile and encoder weights/source. The reference
independently implements image/history/residual/alignment math, using the selected
streaming VAE as a numerical dependency. It never calls native server preprocessing.
Generated global latents are explicitly excluded, not compared to observations.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Sequence
from dataclasses import asdict, dataclass
from typing import Protocol

import numpy as np

from robotactile.evaluation import validate_episode_receipt
from robotactile.input_validation import (
    compare_tensor_input,
    read_forward_evidence,
    read_tensor_input,
)
from robotactile.kernel.contracts import ObservationRecord
from robotactile.model_support.n0_normalization import (
    LEGACY_NORMALIZATION,
    NORMALIZATION_REVISIONS,
    UINT8_NORMALIZATION,
)
from robotactile.observation_archive import read_observation_evidence
from robotactile.protocol import content_hash

GLOBAL = "tactile_global_latent"
LOCAL = "tactile_local_latent"
SENSORS = "tactile_sensor_ids"
MODULE = "n0.transformer.conditioning"


@dataclass(frozen=True)
class N0TactileProfile:
    """Caller-selected serving semantics, never inferred from matching tensors."""

    image_size: tuple[int, int]
    slots: tuple[str, ...]
    sensor_ids: tuple[int, ...]
    reverse_channels: bool
    local_mode: str
    global_zero: bool
    dtype: str
    use_cfg: bool
    tactile_denoise: bool
    action_cold_clamp: bool
    action_per_frame: int
    frame_chunk_size: int
    video_timesteps: tuple[float, ...]
    action_timesteps: tuple[float, ...]
    normalization_revision: str = UINT8_NORMALIZATION

    def __post_init__(self) -> None:
        if (
            len(self.image_size) != 2
            or any(type(n) is not int or n < 1 for n in self.image_size)
            or not self.slots
            or len(set(self.slots)) != len(self.slots)
            or any(slot not in {"left", "right"} for slot in self.slots)
            or len(self.slots) != len(self.sensor_ids)
            or any(type(n) is not int or n < 0 for n in self.sensor_ids)
            or self.local_mode not in {"current", "residual"}
            or self.normalization_revision not in NORMALIZATION_REVISIONS
            or self.dtype not in {"torch.float32", "torch.float16", "torch.bfloat16"}
            or type(self.action_per_frame) is not int
            or self.action_per_frame not in {4, 12}
            or self.frame_chunk_size != 2
            or type(self.frame_chunk_size) is not int
            or any(
                type(getattr(self, field)) is not bool
                for field in (
                    "reverse_channels",
                    "global_zero",
                    "use_cfg",
                    "tactile_denoise",
                    "action_cold_clamp",
                )
            )
            or any(
                not times
                or any(
                    type(t) not in (int, float) or not math.isfinite(t) or t < 0
                    for t in times
                )
                for times in (self.video_timesteps, self.action_timesteps)
            )
        ):
            raise ValueError("unsupported or incomplete frozen N0 tactile profile")


class TactileEncoder(Protocol):
    """One independent streaming cache; output normalized [S,C,F,H,W]."""

    def clear_cache(self) -> None: ...

    def encode(self, residual: np.ndarray) -> np.ndarray: ...


class WanTactileEncoder:
    """Small optional Torch bridge to a caller-owned streaming VAE, not a server."""

    def __init__(self, streaming_vae: object, *, dtype: str):
        import torch

        if dtype not in {"torch.float32", "torch.float16", "torch.bfloat16"}:
            raise ValueError("unsupported VAE input dtype")
        self.stream = streaming_vae
        self.dtype = getattr(torch, dtype.removeprefix("torch."))

    def clear_cache(self) -> None:
        self.stream.clear_cache()

    def encode(self, residual: np.ndarray) -> np.ndarray:
        import torch

        vae = self.stream.vae
        device = next(vae.parameters()).device
        with torch.no_grad():
            moments = self.stream.encode_chunk(
                torch.from_numpy(residual).to(device=device, dtype=self.dtype)
            )
            if moments.ndim != 5 or moments.shape[1] % 2:
                raise ValueError("VAE must return paired mean/log-variance channels")
            mu = moments[:, : moments.shape[1] // 2]
            mean = torch.tensor(vae.config.latents_mean, device=device).reshape(
                1, -1, 1, 1, 1
            )
            inverse_std = (
                1 / torch.tensor(vae.config.latents_std, device=device)
            ).reshape(1, -1, 1, 1, 1)
            normalized = ((mu.float() - mean) * inverse_std).to(mu.dtype).to(self.dtype)
            # NumPy has no standard BF16 dtype; retain its exact represented
            # values in FP32 and compare using the explicit profile dtype.
            if normalized.dtype == torch.bfloat16:
                normalized = normalized.float()
            return normalized.cpu().numpy().copy()


class N0TactileReference:
    """One condition's cold seed and two isolated VAE caches, advanced by commits."""

    def __init__(
        self,
        profile: N0TactileProfile,
        global_encoder: TactileEncoder,
        local_encoder: TactileEncoder,
    ):
        if global_encoder is local_encoder:
            raise ValueError("global and local require independent streaming caches")
        self.profile = profile
        self.encoders = {GLOBAL: global_encoder, LOCAL: local_encoder}
        for encoder in self.encoders.values():
            encoder.clear_cache()
        self.first: np.ndarray | None = None
        self.previous: np.ndarray | None = None
        self.latents: dict[str, np.ndarray] | None = None
        self.commits = 0

    def _encode(
        self, observations: Sequence[ObservationRecord]
    ) -> dict[str, np.ndarray]:
        # cv2 is the frozen interpolation primitive, not the production wrapper.
        # No simulator/policy/transport code is imported to prepare these inputs.
        import cv2

        p = self.profile
        frames = []
        for slot in p.slots:
            stream = []
            for observation in observations:
                sensor = observation.sensor(slot)
                image = sensor.payload
                if (
                    not sensor.payload_present
                    or image is None
                    or image.dtype != np.uint8
                    or image.ndim != 3
                    or image.shape[-1] != 3
                ):
                    raise ValueError("N0 reference requires present uint8 RGB tactile")
                if p.reverse_channels:
                    image = image[..., ::-1]
                image = cv2.resize(
                    image, p.image_size[::-1], interpolation=cv2.INTER_AREA
                )
                stream.append(image.transpose(2, 0, 1).astype(np.float32))
            frames.append(np.stack(stream, axis=1))
        value = np.stack(frames)
        if self.first is None:
            self.first = value[:, :, 0].copy()
            self.previous = self.first.copy()
        # Ingress is uint8, including all-black/0-or-1 chunks. Historical source
        # replay remains explicit and cannot be confused with the corrected math.
        scale = np.float32(
            255
            if p.normalization_revision != LEGACY_NORMALIZATION or value.max() > 1.5
            else 1
        )
        global_residual = (value - self.first[:, :, None]) / scale
        if p.local_mode == "current":
            local_residual = value / scale * np.float32(2) - np.float32(1)
        else:
            preceding = np.concatenate(
                (self.previous[:, :, None], value[:, :, :-1]), axis=2
            )
            local_residual = (value - preceding) / scale
        result = {}
        for name, residual in ((GLOBAL, global_residual), (LOCAL, local_residual)):
            latent = self.encoders[name].encode(np.ascontiguousarray(residual))
            if (
                not isinstance(latent, np.ndarray)
                or latent.ndim != 5
                or latent.shape[0] != len(p.slots)
                or not np.isfinite(latent).all()
            ):
                raise ValueError("invalid reference VAE latent")
            result[name] = latent[None].copy()
        if result[GLOBAL].shape != result[LOCAL].shape:
            raise ValueError("global/local latent geometry differs")
        if p.global_zero:
            result[GLOBAL] = np.zeros_like(result[GLOBAL])
        result[SENSORS] = np.array([p.sensor_ids], dtype=np.int64)
        self.previous = value[:, :, -1].copy()
        return result

    def cold_start(self, observation: ObservationRecord) -> None:
        if self.latents is not None:
            raise ValueError("reference cold seed already consumed")
        self.latents = self._encode([observation])
        if self.latents[GLOBAL].shape[3] != 1:
            raise ValueError("cold seed must encode exactly one latent frame")

    def commit(self, keyframes: Sequence[ObservationRecord]) -> None:
        if self.latents is None or len(keyframes) != (4 if self.commits == 0 else 8):
            raise ValueError("N0 grounding requires a cold seed and complete keyframes")
        continuation = self._encode(keyframes)
        if self.commits == 0:
            for key in (GLOBAL, LOCAL):
                continuation[key] = np.concatenate(
                    (self.latents[key], continuation[key]), axis=3
                )
        if any(
            continuation[key].shape[3] != self.profile.frame_chunk_size
            for key in (GLOBAL, LOCAL)
        ):
            raise ValueError("grounded tactile and action/video frame count differ")
        self.latents = continuation
        self.commits += 1

    def expected_inputs(self) -> dict[str, np.ndarray]:
        if self.latents is None:
            raise ValueError("reference requires a cold seed")
        return {
            name: np.repeat(value, 2 if self.profile.use_cfg else 1, axis=0)
            for name, value in self.latents.items()
        }


def validate_n0_observed_tactile_evidence(
    document: dict,
    *,
    profile: N0TactileProfile,
    reference_factory: Callable[[], N0TactileReference],
    atol: float = 0.0,
    query_limit: int | None = None,
) -> dict:
    """Validate all selected calls in an explicit query prefix with full history.

    No acceptance/score is changed. Source/weights and this profile must be
    caller-bound. A limited prefix is reported as partial, never a whole episode.
    """
    if type(profile) is not N0TactileProfile or not callable(reference_factory):
        raise TypeError("explicit N0 profile and fresh reference factory required")
    if type(atol) not in (int, float) or not math.isfinite(atol) or atol < 0:
        raise ValueError("finite nonnegative tolerance required")
    validate_episode_receipt(
        document,
        require_clean=document.get("condition") == "Clean",
        require_cleanup=False,
    )
    streams = read_observation_evidence(document)
    groups = read_forward_evidence(document)
    episode = document["episode"]
    count = episode["query_count"] if query_limit is None else query_limit
    if type(count) is not int or not 1 <= count <= episode["query_count"]:
        raise ValueError("query limit must select a nonempty initial prefix")
    reference = reference_factory()
    if (
        not isinstance(reference, N0TactileReference)
        or reference.profile != profile
        or reference.latents is not None
    ):
        raise ValueError(
            "factory must create a fresh reference for the selected profile"
        )
    reference.cold_start(
        streams["delivered"][episode["inputs"][0]["observation_index"]]
    )
    max_errors: dict[str, float] = {}
    compared = excluded = forwards = 0
    schedule = [(False, t) for t in profile.video_timesteps] + [
        (True, t) for t in profile.action_timesteps
    ]
    for q in range(count):
        selected = [e for e in groups[q] if e["module"] == MODULE]
        if len(selected) != len(schedule):
            raise ValueError(
                f"query {q}: forward sequence differs from frozen N0 schedule"
            )
        expected = reference.expected_inputs()
        for event, (action_mode, t) in zip(selected, schedule, strict=True):
            if (
                event["call_status"] != "completed"
                or event["capture_error"] is not None
            ):
                raise ValueError("N0 selected forward did not complete capture")
            rows = event["inputs"]
            names = {GLOBAL, SENSORS, "timesteps"} | ({LOCAL} if action_mode else set())
            if (
                not isinstance(rows, list)
                or len(rows) != len(names)
                or {r["name"] for r in rows} != names
            ):
                raise ValueError("N0 forward fields differ from frozen phase order")
            times = np.full(
                (2 if profile.use_cfg else 1, profile.frame_chunk_size),
                t,
                dtype=np.float32,
            )
            if q == 0 and (not action_mode or profile.action_cold_clamp):
                times[:, 0] = 0
            for row in rows:
                name = row["name"]
                if name == GLOBAL and action_mode and profile.tactile_denoise:
                    actual = read_tensor_input(row)
                    if (
                        actual.shape != expected[GLOBAL].shape
                        or row["dtype"] != profile.dtype
                    ):
                        raise ValueError(
                            "generated global latent metadata differs from profile"
                        )
                    excluded += 1
                    continue
                target = times if name == "timesteps" else expected[name]
                dtype = profile.dtype if name in (GLOBAL, LOCAL) else None
                error = compare_tensor_input(
                    row,
                    target,
                    atol if name in (GLOBAL, LOCAL) else 0,
                    reference_dtype=dtype,
                )
                max_errors[name] = max(max_errors.get(name, 0.0), error)
                compared += 1
            forwards += 1
        if q + 1 < count:
            commit = episode["commits"][q]
            n = profile.action_per_frame * (1 if q == 0 else profile.frame_chunk_size)
            if (
                commit["terminal_signal"] != "running"
                or len(commit["executed_actions"]) != n
                or len(commit["observation_indices"]) != n
            ):
                raise ValueError("continuing N0 query needs a full nonterminal chunk")
            every = profile.action_per_frame // 4
            indices = commit["observation_indices"][every - 1 :: every]
            reference.commit([streams["delivered"][index] for index in indices])
    return {
        "schema": "robotactile.n0-observed-tactile-validation.v1",
        "scope": "delivered_history_to_observed_tactile_forward_arguments",
        "profile_sha256": content_hash(asdict(profile)),
        "matched_queries": count,
        "total_queries": episode["query_count"],
        "full_episode_validated": count == episode["query_count"],
        "matched_forwards": forwards,
        "matched_tensors": compared,
        "grounding_commits_replayed": reference.commits,
        "excluded_generated_global_tensors": excluded,
        "atol": float(atol),
        "max_abs_error": max_errors,
        "fault_operator_validated": False,
        "causal_use_verified": False,
        "scientific_outcome_rejudged": False,
    }
