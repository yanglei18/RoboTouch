"""Explicit dependency injection: no auto-scanning, fallback model, or GPU import."""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Generic, TypeVar

T = TypeVar("T")


@dataclass(frozen=True)
class AdapterConfig:
    name: str
    options_json: str

    def __post_init__(self) -> None:
        if not isinstance(self.name, str) or not self.name.strip():
            raise ValueError("adapter name must be a nonempty string")
        _ = self.options  # Fail before acquiring runtime resources.

    @classmethod
    def from_dict(cls, name: str, options: Mapping[str, object]) -> AdapterConfig:
        return cls(name, json.dumps(dict(options), allow_nan=False))

    @property
    def options(self) -> dict[str, object]:
        def pairs(items):
            result = {}
            for key, value in items:
                if key in result:
                    raise ValueError(f"duplicate config field: {key}")
                result[key] = value
            return result

        def reject_constant(value):
            raise ValueError(f"non-finite config value: {value}")

        value = json.loads(
            self.options_json, object_pairs_hook=pairs, parse_constant=reject_constant
        )
        if not isinstance(value, dict):
            raise ValueError("adapter options must be a JSON object")
        json.dumps(value, allow_nan=False)  # Also reject exponent overflow (1e999).
        return value


class Registry(Generic[T]):
    """Register a factory that accepts config; runtime dependencies stay injectable."""

    def __init__(self) -> None:
        self._factories: dict[str, Callable[[AdapterConfig], T]] = {}

    def register(
        self, name: str
    ) -> Callable[[Callable[[AdapterConfig], T]], Callable[[AdapterConfig], T]]:
        def decorate(
            factory: Callable[[AdapterConfig], T],
        ) -> Callable[[AdapterConfig], T]:
            if not name or name in self._factories:
                raise ValueError(f"duplicate/empty plugin name: {name}")
            self._factories[name] = factory
            return factory

        return decorate

    def create(self, cfg: AdapterConfig) -> T:
        if cfg.name not in self._factories:
            raise KeyError(
                f"unknown plugin: {cfg.name}; available={sorted(self._factories)}"
            )
        return self._factories[cfg.name](cfg)

    def names(self) -> tuple[str, ...]:
        return tuple(sorted(self._factories))

    @classmethod
    def from_factories(
        cls, factories: Mapping[str, Callable[[AdapterConfig], T]]
    ) -> Registry[T]:
        registry: Registry[T] = cls()
        for name, factory in factories.items():
            registry.register(name)(factory)
        return registry
