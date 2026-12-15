"""Local helpers. The top-level package defines the public API once."""

import robotouch as _root

__all__ = _root.__all__


def __getattr__(name: str):
    if name in __all__:
        return getattr(_root, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def __dir__():
    return sorted(set(globals()) | set(__all__))
