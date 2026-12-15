"""Camera and tactile preprocessing shared by the official ACT adapter."""

from __future__ import annotations

import numpy as np

from robotactile.kernel.contracts import Array

_IMAGENET_MEAN = np.asarray((0.485, 0.456, 0.406), dtype=np.float32)[:, None, None]


_IMAGENET_STD = np.asarray((0.229, 0.224, 0.225), dtype=np.float32)[:, None, None]


def _require_rgb(value: object, name: str) -> Array:
    if not isinstance(value, np.ndarray):
        raise TypeError(f"{name} must be a numpy array")
    if value.dtype != np.uint8 or value.ndim != 3 or value.shape[-1] != 3:
        raise ValueError(f"{name} must be exact uint8 HWC RGB")
    if not value.flags.c_contiguous:
        raise ValueError(f"{name} must be contiguous")
    return value


def _linear_resample_matrix(source_size: int, target_size: int) -> Array:
    scale = source_size / target_size
    support = max(scale, 1.0)
    matrix = np.zeros((target_size, source_size), dtype=np.float32)
    for target_index in range(target_size):
        center = (target_index + 0.5) * scale - 0.5
        first = max(0, int(np.ceil(center - support)))
        last = min(source_size - 1, int(np.floor(center + support)))
        source_indices = np.arange(first, last + 1, dtype=np.int64)
        weights = np.maximum(0.0, 1.0 - np.abs(source_indices - center) / support)
        weights /= weights.sum()
        matrix[target_index, first : last + 1] = weights.astype(np.float32)
    return matrix


def _resize_chw_bilinear(value: Array, size: int = 256) -> Array:
    """Match torchvision's antialiased tensor bilinear Resize exactly."""

    _, source_height, source_width = value.shape
    vertical = _linear_resample_matrix(source_height, size)
    horizontal = _linear_resample_matrix(source_width, size)
    resized_height = np.einsum("oh,chw->cow", vertical, value, optimize=True)
    resized = np.einsum("pw,cow->cop", horizontal, resized_height, optimize=True)
    return np.ascontiguousarray(resized, dtype=np.float32)


def preprocess_camera(value: object) -> Array:
    """Match ToTensor -> Resize(256) -> ImageNet normalization."""

    rgb = _require_rgb(value, "camera top")
    chw = np.transpose(rgb, (2, 0, 1)).astype(np.float32) / np.float32(255.0)
    return np.ascontiguousarray(
        (_resize_chw_bilinear(chw) - _IMAGENET_MEAN) / _IMAGENET_STD
    )


def preprocess_tactile(value: object, slot_id: str) -> Array:
    """Match ToTensor -> Resize(256), with no ImageNet normalization."""

    rgb = _require_rgb(value, f"tactile {slot_id}")
    chw = np.transpose(rgb, (2, 0, 1)).astype(np.float32) / np.float32(255.0)
    return _resize_chw_bilinear(chw)
