"""Compatibility aliases for the public backend boundary error contracts."""

from robotactile.model_support.execution.contracts import (
    ActionBoundsRejected,
)
from robotactile.model_support.execution.contracts import (
    BackendConversionError as UniVTACConversionError,
)

__all__ = ["ActionBoundsRejected", "UniVTACConversionError"]
