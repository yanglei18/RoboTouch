"""Load the released ACT runtime at the owned policy boundary; no runner."""

from __future__ import annotations

import importlib
import importlib.util
import pickle
import sys
from collections.abc import Mapping
from contextlib import contextmanager
from pathlib import Path
from types import MappingProxyType, ModuleType
from typing import Any, BinaryIO, Iterator, Optional, cast

import numpy as np

from robotactile.kernel.contracts import Array
from robotactile.model_support.action_specs import QPOS8_ACTION_SPEC
from robotactile.model_support.closed_loop.contracts import PolicyIdentity
from robotactile.model_support.policies.tactile_availability import ConfigIdentityPolicy
from robotactile.model_support.policies.univtac_official_act import (
    OfficialACTProfile,
    OfficialUniVTACACTPolicy,
    RuntimeInputTransform,
)
from robotactile.resources import ResourceScope

from .assets.act import OfficialUniVTACACTArtifactManifest
from .assets.io import file_sha256, verify_source

_STAT_KEYS = frozenset({"qpos_mean", "qpos_std", "action_mean", "action_std"})


class _RestrictedStatsUnpickler(pickle.Unpickler):
    """Allow only numpy array reconstruction after a trusted SHA256 match."""

    _ALLOWED = frozenset(
        {
            ("numpy", "dtype"),
            ("numpy", "ndarray"),
            ("numpy.core.multiarray", "_reconstruct"),
            ("numpy.core.multiarray", "scalar"),
            ("numpy._core.multiarray", "_reconstruct"),
            ("numpy._core.multiarray", "scalar"),
        }
    )

    def find_class(self, module: str, name: str) -> Any:
        if (module, name) not in self._ALLOWED:
            raise pickle.UnpicklingError(f"forbidden stats global: {module}.{name}")
        return super().find_class(module, name)


def _read_restricted_stats(handle: BinaryIO) -> object:
    return _RestrictedStatsUnpickler(handle).load()


def _load_stats(path: Path) -> Mapping[str, Array]:
    """Load hash-authorized numpy data; pickle remains a bounded trust boundary."""

    with path.open("rb") as handle:
        raw = _read_restricted_stats(handle)
    if not isinstance(raw, Mapping) or not _STAT_KEYS.issubset(raw):
        raise ValueError("official ACT stats must contain four normalization arrays")
    result: dict[str, Array] = {}
    for name in _STAT_KEYS:
        value = raw[name]
        if type(value) is not np.ndarray:
            raise TypeError(f"official ACT stat {name} must be an exact numpy array")
        if value.dtype != np.float32:
            raise TypeError(f"official ACT stat {name} must use exact float32")
        if value.shape != (8,):
            raise ValueError(f"official ACT stat {name} must have exact shape (8,)")
        if not np.isfinite(value).all():
            raise ValueError(f"official ACT stat {name} must be finite")
        if name.endswith("_std") and not np.all(value > 0.0):
            raise ValueError(f"official ACT stat {name} must be strictly positive")
        frozen = np.ascontiguousarray(value.copy())
        frozen.setflags(write=False)
        result[name] = frozen
    return MappingProxyType(result)


def _runtime_args(
    profile: OfficialACTProfile,
    task_id: str,
    encoder_path: Path,
    device_name: str,
) -> dict[str, object]:
    tactile_names = (
        ["tac_left", "tac_right"] if profile is OfficialACTProfile.UNIVTAC else []
    )
    return {
        "state_dim": 8,
        "kl_weight": 10.0,
        "chunk_size": 50,
        "hidden_dim": 512,
        "dim_feedforward": 3200,
        "temporal_agg": True,
        "device": device_name,
        "ckpt_dir": "",
        "policy_class": "ACT",
        "task_name": task_id,
        "seed": 0,
        "num_epochs": 1,
        "num_steps": 4000,
        "batch_size": 64,
        "save_freq": 1000,
        "position_embedding": "sine",
        "lr_vision_backbone": 0.00001,
        "weight_decay": 0.0001,
        "lr": 0.00001,
        "masks": False,
        "dilation": False,
        "backbone": "resnet18",
        "nheads": 8,
        "enc_layers": 4,
        "dec_layers": 7,
        "pre_norm": False,
        "dropout": 0.1,
        "camera_names": ["cam_high"],
        "tactile_names": tactile_names,
        "lr_tactile_backbone": 0.00001 if tactile_names else 0.0,
        "tactile_masks": False,
        "tactile_backbone": "resnet18",
        "tactile_ckpt": str(encoder_path),
        "tactile_dilation": False,
    }


def _pinned_module(
    module_name: str,
    expected_path: Path,
) -> ModuleType:
    module = sys.modules.get(module_name)
    if type(module) is not ModuleType or module.__name__ != module_name:
        raise RuntimeError(f"pinned official ACT {module_name} module is unavailable")
    module_file = getattr(module, "__file__", None)
    if not isinstance(module_file, str):
        raise RuntimeError(f"pinned official ACT {module_name} origin is unavailable")
    try:
        actual_path = Path(module_file).resolve(strict=True)
        pinned_path = expected_path.resolve(strict=True)
    except OSError as error:
        raise RuntimeError(
            f"pinned official ACT {module_name} origin cannot be resolved"
        ) from error
    if actual_path != pinned_path:
        raise RuntimeError(f"pinned official ACT {module_name} origin mismatch")
    return module


@contextmanager
def _disable_pinned_resnet_pretraining(source_path: Path) -> Iterator[None]:
    """Disable upstream torchvision downloads for one runtime construction."""

    source_root = source_path.parent
    backbone = _pinned_module(
        "detr.models.backbone",
        source_root / "detr/models/backbone.py",
    )
    misc = _pinned_module(
        "util.misc",
        source_root / "detr/util/misc.py",
    )
    original = getattr(backbone, "is_main_process", None)
    canonical = getattr(misc, "is_main_process", None)
    if not callable(original) or original is not canonical:
        raise RuntimeError("pinned official ACT is_main_process identity mismatch")
    if getattr(original, "__module__", None) != "util.misc":
        raise RuntimeError("pinned official ACT is_main_process owner mismatch")
    code = getattr(original, "__code__", None)
    if code is None:
        raise RuntimeError("pinned official ACT is_main_process code is unavailable")
    try:
        function_path = Path(code.co_filename).resolve(strict=True)
        expected_path = (source_root / "detr/util/misc.py").resolve(strict=True)
    except (AttributeError, OSError) as error:
        raise RuntimeError(
            "pinned official ACT is_main_process source cannot be resolved"
        ) from error
    if function_path != expected_path:
        raise RuntimeError("pinned official ACT is_main_process source mismatch")

    def disabled_is_main_process() -> bool:
        return False

    backbone.__dict__["is_main_process"] = disabled_is_main_process
    try:
        if getattr(backbone, "is_main_process", None) is not disabled_is_main_process:
            raise RuntimeError(
                "pinned official ACT pretraining guard was not installed"
            )
        yield
    finally:
        backbone.__dict__["is_main_process"] = original


def _construct_pinned_upstream_runtime(
    *,
    source_path: Path,
    source_sha256: str,
    profile: OfficialACTProfile,
    task_id: str,
    encoder_path: Path,
    device_name: str,
    torch_module: Any,
) -> Any:
    """Import upstream ``ACT`` directly without importing its outer ``Policy``."""

    occupied = tuple(sys.modules)
    if any(name == "detr" or name.startswith("detr.") for name in occupied):
        raise RuntimeError("official ACT cannot shadow an existing detr module")
    if any(name == "util" or name.startswith("util.") for name in occupied):
        raise RuntimeError("official ACT cannot shadow an existing util module")
    before = set(sys.modules)
    source_name = f"_robotactile_official_act_{source_sha256[:12]}"
    old_path = list(sys.path)
    try:
        sys.path[:0] = [str(source_path.parent), str(source_path.parent / "detr")]
        spec = importlib.util.spec_from_file_location(source_name, source_path)
        if spec is None or spec.loader is None or spec.origin is None:
            raise ImportError("official ACT source has no filesystem loader")
        if Path(spec.origin).resolve(strict=True) != source_path.resolve(strict=True):
            raise ValueError("official ACT import origin mismatch")
        module = importlib.util.module_from_spec(spec)
        sys.modules[source_name] = module
        spec.loader.exec_module(module)
        runtime_class = getattr(module, "ACT", None)
        if (
            runtime_class is None
            or getattr(runtime_class, "__module__", None) != source_name
        ):
            raise ImportError("pinned official ACT class is unavailable")
        cuda_device = getattr(getattr(torch_module, "cuda", None), "device", None)
        if not callable(cuda_device):
            raise RuntimeError("official ACT CUDA device context is unavailable")
        args = _runtime_args(profile, task_id, encoder_path, device_name)
        with (
            _disable_pinned_resnet_pretraining(source_path),
            cuda_device(device_name),
        ):
            return runtime_class(args)
    finally:
        sys.path[:] = old_path
        for name in tuple(set(sys.modules) - before):
            if (
                name == source_name
                or name == "detr"
                or name.startswith("detr.")
                or name == "util"
                or name.startswith("util.")
            ):
                sys.modules.pop(name, None)


def _release_runtime(runtime: Optional[Any], torch_module: Any) -> None:
    if runtime is not None:
        close = getattr(runtime, "close", None)
        if callable(close):
            close()
    empty_cache = getattr(getattr(torch_module, "cuda", None), "empty_cache", None)
    if callable(empty_cache):
        empty_cache()


class _OwnedRuntime:
    def __init__(self, runtime: Any, torch_module: Any) -> None:
        self._runtime: Optional[Any] = runtime
        self._torch = torch_module

    def reset(self) -> None:
        if self._runtime is None:
            raise RuntimeError("official ACT runtime is closed")
        self._runtime.reset()

    def get_action(self, observation: Mapping[str, object]) -> Array:
        if self._runtime is None:
            raise RuntimeError("official ACT runtime is closed")
        action = self._runtime.get_action(observation)
        if (
            isinstance(action, np.ndarray)
            and action.dtype == np.float64
            and action.shape == (1, 8)
            and np.isfinite(action).all()
        ):
            # Upstream temporal aggregation builds its exponential weights with
            # NumPy's float64 default and promotes an otherwise float32 action.
            # Canonicalize only that exact, finite official output at the pinned
            # runtime boundary; the policy keeps rejecting every other mismatch.
            return np.ascontiguousarray(action, dtype=np.float32)
        return cast(Array, action)

    def close(self) -> None:
        if self._runtime is None:
            return
        runtime, self._runtime = self._runtime, None
        _release_runtime(runtime, self._torch)


def _torch_transform(torch_module: Any) -> RuntimeInputTransform:
    def transform(value: Mapping[str, Array]) -> Mapping[str, object]:
        result: dict[str, object] = {"qpos": value["qpos"]}
        for key in value.keys() - {"qpos"}:
            result[key] = torch_module.from_numpy(np.ascontiguousarray(value[key]))
        return result

    return transform


def validate_assets(manifest: OfficialUniVTACACTArtifactManifest) -> None:
    verify_source("act", manifest.upstream_root, manifest.upstream_commit)
    for name in ("checkpoint", "stats", "encoder", "source", "config"):
        if file_sha256(getattr(manifest, name + "_path"), name) != getattr(
            manifest, name + "_sha256"
        ):
            raise ValueError(f"official ACT {name} SHA256 mismatch")


def construct_runtime(
    manifest: OfficialUniVTACACTArtifactManifest, device: str, torch: Any
) -> Any:
    return _construct_pinned_upstream_runtime(
        source_path=manifest.source_path,
        source_sha256=manifest.source_sha256,
        profile=manifest.profile,
        task_id=manifest.task_id,
        encoder_path=manifest.encoder_path,
        device_name=device,
        torch_module=torch,
    )


def load_policy(
    scope: ResourceScope,
    manifest: OfficialUniVTACACTArtifactManifest,
    identity: PolicyIdentity,
    *,
    device: str,
) -> OfficialUniVTACACTPolicy:
    # The caller has bound the scientific/request identity. The native adapter
    # uses the original config digest and never a protocol-decorated digest.
    from dataclasses import replace

    native_identity = replace(identity, config_sha256=manifest.config_sha256)
    tactile = manifest.profile is OfficialACTProfile.UNIVTAC
    if (
        identity.checkpoint_sha256 != manifest.checkpoint_sha256
        or identity.action_spec != QPOS8_ACTION_SPEC
        or identity.consumes_tactile is not tactile
        or identity.supports_structural_absence is tactile
    ):
        raise ValueError("official ACT identity/profile capabilities mismatch")
    if not isinstance(device, str) or not device.startswith("cuda"):
        raise ValueError("official ACT runtime requires a CUDA device")
    validate_assets(manifest)
    stats = _load_stats(manifest.stats_path)
    torch = importlib.import_module("torch")
    state = torch.load(manifest.checkpoint_path, map_location="cpu", weights_only=True)
    if not isinstance(state, Mapping):
        raise TypeError("official ACT checkpoint must contain a state mapping")
    raw = construct_runtime(manifest, device, torch)
    owned = scope.own(_OwnedRuntime(raw, torch))
    raw.policy.load_state_dict(state, strict=True)
    raw.stats = stats
    policy = OfficialUniVTACACTPolicy(
        native_identity,
        owned,
        artifact_task=manifest.task_id,
        profile=manifest.profile,
        input_transform=_torch_transform(torch),
    )
    return (
        ConfigIdentityPolicy(identity, policy)
        if identity != native_identity
        else policy
    )
