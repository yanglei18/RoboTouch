"""Optional PyTorch adapter for the closed-loop policy protocol."""

from __future__ import annotations

import hashlib
import io
from collections.abc import Callable
from copy import deepcopy
from pathlib import Path
from typing import TYPE_CHECKING, Any

from robotouch import api

if TYPE_CHECKING:
    import torch


def _torch():
    try:
        import torch
    except ModuleNotFoundError as exc:
        if exc.name != "torch":
            raise
        raise ImportError("TorchPolicy requires PyTorch. Run python -m pip install torch") from exc
    return torch


def _read_weights(path: str | Path):
    data = Path(path).read_bytes()
    state = _torch().load(io.BytesIO(data), map_location="cpu", weights_only=True)
    return state, hashlib.sha256(data).hexdigest()


class TorchPolicy:
    """Run model(preprocess(observation, device)) for one episode at a time."""

    def __init__(
        self,
        model: torch.nn.Module,
        *,
        identity: api.PolicyIdentity,
        preprocess: Callable[[api.ObservationRecord, torch.device], Any],
        device: str | torch.device = "cpu",
        batched: bool = True,
        postprocess: Callable[[Any], torch.Tensor] | None = None,
        on_reset: Callable[[api.PolicyEpisodeContext], None] | None = None,
        on_commit: Callable[[api.PolicyExecution], None] | None = None,
        on_abort: Callable[[str], None] | None = None,
        on_close: Callable[[], None] | None = None,
    ) -> None:
        self.identity = identity
        self.device = _torch().device(device)
        self.model = model.to(self.device).eval()
        self.preprocess = preprocess
        self.batched = batched
        self.postprocess = postprocess
        self.on_reset = on_reset
        self.on_commit = on_commit
        self.on_abort = on_abort
        self.on_close = on_close

    @staticmethod
    def load_state_dict(model: torch.nn.Module, path: str | Path) -> str:
        """Load a trusted raw state_dict and return the digest of the exact bytes read."""
        state, digest = _read_weights(path)
        model.load_state_dict(state, strict=True)
        return digest

    @classmethod
    def from_checkpoint(
        cls,
        path: str | Path,
        *,
        model_factory: Callable[[], torch.nn.Module],
        identity: Callable[[str], api.PolicyIdentity],
        preprocess: Callable[[api.ObservationRecord, torch.device], Any],
        device: str | torch.device = "cpu",
        batched: bool = True,
        postprocess: Callable[[Any], torch.Tensor] | None = None,
    ) -> Callable[[api.ResourceScope], TorchPolicy]:
        """Read CPU weights once and return a factory for independent episodes.

        Supply a fresh module constructor and stateless transforms. The identity
        builder receives the SHA-256 of the file bytes used for this factory.
        """
        state, digest = _read_weights(path)
        policy_id = identity(digest)
        if not isinstance(policy_id, api.PolicyIdentity) or policy_id.checkpoint_sha256 != digest:
            raise ValueError("Policy identity does not match the checkpoint bytes")

        def make_policy(scope: api.ResourceScope) -> TorchPolicy:
            model = model_factory()
            # Custom loading hooks may mutate or retain their input tensors.
            model.load_state_dict(deepcopy(state), strict=True)
            return cls(
                model, identity=policy_id, preprocess=preprocess, device=device,
                batched=batched, postprocess=postprocess,
            )

        return make_policy

    def reset(self, context: api.PolicyEpisodeContext) -> None:
        if self.on_reset is not None:
            self.on_reset(context)

    def infer(self, observation: api.ObservationRecord) -> api.ActionPlan:
        torch = _torch()
        with torch.inference_mode():
            output = self.model(self.preprocess(observation, self.device))
            actions = self.postprocess(output) if self.postprocess is not None else output
            if not isinstance(actions, torch.Tensor) or not actions.is_floating_point():
                raise TypeError("Expected a floating action tensor. Check postprocess.")
            if self.batched:
                if actions.ndim not in (2, 3) or actions.shape[0] != 1:
                    raise ValueError("Expected [1, 8] or [1, H, 8] for batched=True")
                actions = actions[0]
            if actions.ndim == 1:
                actions = actions.unsqueeze(0)
            return api.ActionPlan(
                self.identity.action_spec,
                observation.step_index,
                actions.detach().to(device="cpu", dtype=torch.float32).numpy(),
            )

    def commit(self, execution: api.PolicyExecution) -> None:
        if self.on_commit is not None:
            self.on_commit(execution)

    def abort(self, reason_code: str) -> None:
        if self.on_abort is not None:
            self.on_abort(reason_code)

    def close(self) -> None:
        if self.on_close is not None:
            self.on_close()
