"""A fixed two-input PyTorch controller for the synthetic contact task."""

from pathlib import Path

import numpy as np
import torch
from torch import nn


class BalancePolicy(nn.Module):
    """Steer toward the dimmer fingertip by one step."""

    def __init__(self):
        super().__init__()
        self.direction = nn.Linear(2, 1, bias=False)

    def forward(self, brightness: torch.Tensor) -> torch.Tensor:
        return 0.125 * self.direction(brightness).sign()

    @torch.inference_mode()
    def predict(self, *, left, right, qpos) -> np.ndarray:
        # Missing touch is part of the policy contract. Hold if either pad is absent.
        target = qpos.copy()
        if left is None or right is None:
            return target
        brightness = torch.tensor([left.mean(), right.mean()], dtype=torch.float32)
        target[0] += self(brightness).item()
        return target


def load_policy(checkpoint: Path) -> BalancePolicy:
    """Load a trusted raw state dictionary and return a CPU predictor."""
    weights = torch.load(checkpoint, map_location="cpu", weights_only=True)
    policy = BalancePolicy()
    policy.load_state_dict(weights, strict=True)
    return policy.eval()
