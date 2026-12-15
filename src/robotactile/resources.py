"""Construction-time ownership for local, cooperative resources.

This is not a process supervisor: a blocking native close still requires an
external worker/watchdog before a runtime can be qualified for GPU execution.
"""

from __future__ import annotations

from typing import Protocol, TypeVar


class Closable(Protocol):
    def close(self) -> None: ...


T = TypeVar("T", bound=Closable)


class ResourceScope:
    """Register immediately after acquisition; close in reverse order, once."""

    def __init__(self) -> None:
        self._resources: list[Closable] = []
        self._closed = False
        self.cleanup_errors: tuple[str, ...] = ()

    def own(self, resource: T) -> T:
        if self._closed:
            raise RuntimeError("resource scope is closed")
        if not callable(getattr(resource, "close", None)):
            raise TypeError("owned resources must implement close()")
        if not any(item is resource for item in self._resources):
            self._resources.append(resource)
        return resource

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        errors: list[str] = []
        for resource in reversed(self._resources):
            try:
                resource.close()
            except BaseException as exc:
                # Preserve cancellation/primary failure while trying all owners.
                errors.append(f"{type(resource).__name__}: {type(exc).__name__}: {exc}")
        self.cleanup_errors = tuple(errors)
