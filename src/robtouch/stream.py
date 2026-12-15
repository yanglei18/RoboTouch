"""Small offline interface for synchronous fingertip RGB pairs."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

import numpy as np

from robotactile.kernel.constants import SENSOR_SLOTS
from robotactile.kernel.contracts import ContactPhase, canonical_hash
from robotactile.kernel.manifests import FaultManifest
from robotactile.kernel.rest_references import RestReferenceBundle
from robotactile.kernel.streaming import StreamingFaultSession
from robotactile.observations import OpticalSensor, optical_record

from ._profile import preview_manifest


@dataclass(frozen=True, eq=False)
class DeliveredFrame:
    """One preview sample. Sources are for inspection, never policy inputs."""

    index: int
    left: np.ndarray | None
    right: np.ndarray | None
    sources: tuple[str | None, str | None]
    source_indices: tuple[int | None, int | None]

    @property
    def rgb(self) -> np.ndarray | None:
        """Stack the delivered pair, or return None for incomplete delivery."""
        if self.left is None or self.right is None:
            return None
        return np.stack((self.left, self.right))


class TactileFault:
    """Stream paired uint8 RGB through a fault in the default RobTouch protocol.

    Supply samples at every tactile tick, starting with the clean frame at
    index zero. The default window spans ten seconds after this frame.
    Call reset() between episodes. Formal runs use the task's frozen manifest
    and the episode engine, which also validates input and reset evidence.
    """

    def __init__(
        self,
        fault: str,
        *,
        severity: int = 5,
        fps: int = 60,
        seed: int = 17,
        active_frames: int | None = None,
        rest: RestReferenceBundle | None = None,
        spatial_calibration: Mapping[str, Any] | None = None,
    ) -> None:
        if type(severity) is not int or severity != 5:
            raise ValueError("The default RobTouch protocol requires severity=5")
        if type(fps) is not int or fps not in (60, 120):
            raise ValueError("fps must be the tactile frequency, 60 or 120")
        if type(seed) is not int or seed < 0:
            raise ValueError("seed must be a nonnegative integer")
        if active_frames is None:
            active_frames = 10 * fps
        if type(active_frames) is not int or active_frames < 1:
            raise ValueError("active_frames must be a positive integer")
        if fps == 120 and active_frames % 2:
            raise ValueError("120 Hz requires an even number of active frames")
        if rest is not None and not isinstance(rest, RestReferenceBundle):
            raise TypeError("rest must be a RestReferenceBundle with both sensor references")
        self._manifest = preview_manifest(
            fault, fps, seed, active_frames, rest, spatial_calibration
        )
        self._fault = fault
        self._fps = fps
        self._seed = seed
        self._horizon = active_frames + 1
        self._rest = rest
        self._sensors = {
            slot: OpticalSensor(
                slot, f"{slot}_raw", "offline-array-preview",
                rest.calibration_sha256[slot] if rest is not None
                else canonical_hash(f"offline-array-preview-{slot}"),
            )
            for slot in SENSOR_SLOTS
        }
        self.reset()

    @property
    def manifest(self) -> FaultManifest | None:
        """Read the compiled preview parameters. Clean has no fault manifest."""
        return self._manifest

    def reset(self) -> None:
        """Discard all history and restart the same deterministic schedule."""
        self._session = (
            StreamingFaultSession(self._manifest, self._rest)
            if self._manifest is not None else None
        )
        self._index = 0
        self._shape = None if self._rest is None else self._rest.payloads["left"].shape

    def __call__(
        self,
        rgb: np.ndarray,
        *,
        phases: tuple[ContactPhase | str, ContactPhase | str] | None = None,
    ) -> DeliveredFrame:
        """Deliver one [2,H,W,3] pair. Both arguments use left, right order."""
        if self._index >= self._horizon:
            raise ValueError("preview window complete. Call reset() for a new episode")
        if not isinstance(rgb, np.ndarray) or rgb.dtype != np.uint8:
            raise TypeError("supply a NumPy uint8 RGB pair")
        if rgb.ndim != 4 or rgb.shape[0] != 2 or rgb.shape[-1] != 3 or 0 in rgb.shape:
            raise ValueError("expected [2,H,W,3] in left, right order")
        if self._shape is not None and rgb.shape[1:] != self._shape:
            raise ValueError("frame dimensions must match the rest and previous samples")
        if phases is None:
            if self._fault in {"F2", "F3", "F5", "F7"}:
                raise ValueError(f"{self._fault} requires left and right contact phases")
            # The remaining operators do not read phase. Keep this placeholder
            # local to the array preview and out of the returned metadata.
            phases = (ContactPhase.FREE, ContactPhase.FREE)
        if len(phases) != 2:
            raise ValueError("phases must contain the left and right contact phases")
        index = self._index
        sample = optical_record(
            episode_id="offline-array-preview",
            task="array-stream",
            seed=self._seed,
            index=index,
            time_s=index / self._fps,
            tactile=dict(zip(SENSOR_SLOTS, rgb, strict=True)),
            sensors=self._sensors,
            phases={s: ContactPhase(p) for s, p in zip(SENSOR_SLOTS, phases, strict=True)},
            vision={},
            proprio=np.empty(0, dtype=np.float32),
        )
        if self._session is not None:
            sample = self._session.deliver_one(sample)
        self._index += 1
        self._shape = rgb.shape[1:]
        left, right = (sample.observation.sensor(s).payload for s in SENSOR_SLOTS)
        lp, rp = (sample.provenance_for(s) for s in SENSOR_SLOTS)
        return DeliveredFrame(
            index, left, right,
            (lp.physical_source_id if left is not None else None,
             rp.physical_source_id if right is not None else None),
            (lp.source_index, rp.source_index),
        )
