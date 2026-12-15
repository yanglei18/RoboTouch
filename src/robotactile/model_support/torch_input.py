"""Opt-in eager PyTorch forward observation; torch remains an external dependency.

Install on the actual model/encoder module in its owning process. The temporary
instance-forward wrapper runs after PyTorch pre-hooks, observes selected tensor
arguments, and calls the original exactly once. It does not change arguments,
weights, outputs, inference modes, device placement, or model-call cadence.
"""

from __future__ import annotations

import base64
import sys
from collections.abc import Callable, Mapping
from functools import wraps
from typing import Any

from robotactile.input_evidence import (
    TensorInput,
    capture_forward_inputs,
    tensor_payload_sha256,
)


def tensor_input_summary(
    name: str, tensor: Any, *, retain_bytes: bool = False
) -> TensorInput:
    """Hash logical, contiguous tensor bytes with dtype/shape, without casting.

    Copying a CUDA tensor synchronizes that tensor. Enable this diagnostic only
    where that cost is intended. bfloat16 bytes are preserved via a uint8 view;
    unsupported layouts/dtypes become capture_error in the observer, not zeros.
    """
    import torch

    if not isinstance(name, str) or not name:
        raise ValueError("tensor input name must be non-empty")
    if not isinstance(tensor, torch.Tensor):
        raise TypeError(f"{name} is not a torch Tensor")
    if tensor.layout != torch.strided or tensor.is_quantized:
        raise ValueError(f"{name} requires a dense, non-quantized tensor")
    shape, dtype, device = tuple(tensor.shape), str(tensor.dtype), str(tensor.device)
    value = tensor.detach().resolve_conj().resolve_neg().contiguous().cpu()
    # tobytes owns its immutable copy before the model can mutate the input.
    payload = value.reshape(-1).view(torch.uint8).numpy().tobytes()
    digest = tensor_payload_sha256(shape, dtype, sys.byteorder, payload)
    return TensorInput(
        name,
        shape,
        dtype,
        device,
        digest,
        sys.byteorder,
        base64.b64encode(payload).decode("ascii") if retain_bytes else None,
    )


class TorchInputCapture:
    """Temporarily observe a selected eager module, optionally owned by a scope.

    select(args, kwargs) names tensor leaves of the actual forward arguments;
    it must be a pure selector, not a preprocessor. Only those leaves are
    observed. Installing/removing instrumentation requires an idle module.
    Compiled/scripted models and background-thread query propagation are not
    qualified by this interface. A missing event is not successful evidence.
    """

    def __init__(
        self,
        module: Any,
        *,
        name: str,
        select: Callable[[tuple, dict], Mapping[str, Any]],
        retain_bytes: bool = False,
    ) -> None:
        if not isinstance(name, str) or not name or not callable(select):
            raise ValueError("a module name and tensor selector are required")
        self.module, self.name, self.select = module, name, select
        if type(retain_bytes) is not bool:
            raise TypeError("retain_bytes must be boolean")
        self.retain_bytes = retain_bytes
        self._wrapper: Callable | None = None
        self._had_instance_forward = False
        self._original_attribute: Any = None
        self.restore_error: str | None = None

    def install(self) -> TorchInputCapture:
        import torch

        if not isinstance(self.module, torch.nn.Module):
            raise TypeError("capture requires the actual torch.nn.Module")
        if isinstance(self.module, torch.jit.ScriptModule) or hasattr(
            self.module, "_orig_mod"
        ):
            raise ValueError("capture currently supports eager modules only")
        original = self.module.forward
        if self._wrapper is not None or getattr(
            original, "_robotactile_input_capture", False
        ):
            raise RuntimeError("module already has an input capture installed")
        self._had_instance_forward = "forward" in self.module.__dict__
        self._original_attribute = self.module.__dict__.get("forward")

        @wraps(original)
        def observed(*args: Any, **kwargs: Any) -> Any:
            def snapshot() -> tuple[TensorInput, ...]:
                selected = self.select(args, kwargs)
                if not isinstance(selected, Mapping) or not selected:
                    raise ValueError("tensor selector must return a non-empty mapping")
                if any(not isinstance(key, str) or not key for key in selected):
                    raise ValueError("tensor names must be non-empty strings")
                return tuple(
                    tensor_input_summary(
                        key, selected[key], retain_bytes=self.retain_bytes
                    )
                    for key in sorted(selected)
                )

            return capture_forward_inputs(
                self.name, snapshot, lambda: original(*args, **kwargs)
            )

        observed._robotactile_input_capture = True
        self.module.forward = observed
        self._wrapper = observed
        return self

    def close(self) -> None:
        if self._wrapper is None:
            return
        if self.module.__dict__.get("forward") is not self._wrapper:
            self.restore_error = (
                "module.forward was replaced while capture was installed"
            )
            self._wrapper = None
            raise RuntimeError(self.restore_error)
        if self._had_instance_forward:
            self.module.forward = self._original_attribute
        else:
            delattr(self.module, "forward")
        self._wrapper = None

    def __enter__(self) -> TorchInputCapture:
        return self.install()

    def __exit__(self, exc_type: object, exc: BaseException | None, tb: object) -> None:
        try:
            self.close()
        except RuntimeError:
            if exc is None:
                raise
            # Preserve the model exception, including on Python 3.10. The
            # instrumentation object retains restore_error for the caller.
            if hasattr(exc, "add_note"):
                exc.add_note(self.restore_error or "input capture restoration failed")
