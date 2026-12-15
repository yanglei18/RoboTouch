"""Example policy adapter for the 120 Hz UniVTAC Insert Hole binding.

Import bind_checkpoint from your policy module. See README.md for the input
contract. Adapt the transforms to the checkpoint before running the suite.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from hashlib import sha256
from pathlib import Path

import numpy as np
import torch

from robotouch import TorchPolicy, api

FINGERS = ("left", "right")
TACTILE_SHAPE = (240, 320, 3)
ACTION_SPEC = "qpos8_next_step"


def _rgb(image: np.ndarray, device: torch.device) -> torch.Tensor:
    """Copy a delivered HWC image into floating CHW model space."""
    if image.dtype != np.uint8 or image.ndim != 3 or image.shape[-1] != 3:
        raise ValueError("Expected a uint8 HWC RGB image")
    return torch.tensor(image, device=device, dtype=torch.float32).permute(2, 0, 1) / 255


def preprocess(obs: api.ObservationRecord, device: torch.device) -> dict[str, torch.Tensor]:
    """This example assumes the model represents missing touch as black RGB."""
    pads = []
    for finger in FINGERS:
        image = obs.sensor(finger).payload
        if image is None:
            # A1/A2: adapt the model input only. Preserve the absent delivery.
            image = np.zeros(TACTILE_SHAPE, dtype=np.uint8)
        if image.shape != TACTILE_SHAPE:
            raise ValueError(f"Unexpected {finger} tactile shape: {image.shape}")
        pads.append(_rgb(image, device))
    return {
        "head": _rgb(obs.vision["top"], device).unsqueeze(0),
        "wrist": _rgb(obs.vision["wrist_l"], device).unsqueeze(0),
        "touch": torch.stack(pads).unsqueeze(0),
        "qpos": torch.tensor(obs.proprio, device=device, dtype=torch.float32).unsqueeze(0),
    }


def decode(output: torch.Tensor | Mapping[str, torch.Tensor]) -> torch.Tensor:
    """Return absolute joint targets [1, 8] or [1, H, 8] in simulator units."""
    # For normalized predictions, apply the training-time inverse transform here.
    return output["actions"] if isinstance(output, Mapping) else output


def bind_checkpoint(
    model_factory: Callable[[], torch.nn.Module],
    *,
    checkpoint: str | Path,
    model_id: str,
    model_config: dict,
    device: str,
) -> Callable[[api.ResourceScope], TorchPolicy]:
    """Read one trusted raw state_dict and build a fresh model for each episode."""
    config_sha256 = api.canonical_hash({
        "model_id": model_id,
        "model_config": model_config,
        "adapter_sha256": sha256(Path(__file__).read_bytes()).hexdigest(),
        "device": device,
        "action_spec": ACTION_SPEC,
    })

    def identity(digest: str) -> api.PolicyIdentity:
        return api.PolicyIdentity(
            system_id=model_id,
            checkpoint_sha256=digest,
            config_sha256=config_sha256,
            action_spec=ACTION_SPEC,
            consumes_tactile=True,
            supports_structural_absence=True,
        )

    return TorchPolicy.from_checkpoint(
        Path(checkpoint).expanduser(),
        model_factory=model_factory,
        identity=identity,
        preprocess=preprocess,
        postprocess=decode,
        device=device,
    )
