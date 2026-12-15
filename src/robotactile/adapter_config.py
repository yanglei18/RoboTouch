"""Explicit adapter-owned JSON fields; no constructor reflection or auto-coercion."""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping
from dataclasses import MISSING, dataclass, field, fields
from types import MappingProxyType

from robotactile.model_support.closed_loop.contracts import PolicyIdentity
from robotactile.model_support.closed_loop.interfaces import ClosedLoopPolicy as Policy
from robotactile.registry import AdapterConfig


@dataclass(frozen=True)
class ConfigField:
    """One public field. Defaults describe the constructor, never rewrite JSON.

    A decoder is an explicit, pure value conversion owned by the adapter, not a
    generic dataclass/enum parser. Native constructors retain semantic checks.
    """

    type: str
    default: object = field(default_factory=lambda: MISSING)
    decode: Callable[[object], object] | None = None
    describe_default: Callable[[object], object] | None = None

    def describe(self) -> dict[str, object]:
        result: dict[str, object] = {
            "type": self.type,
            "required": self.default is MISSING,
        }
        if self.default is not MISSING:
            value = (
                self.describe_default(self.default)
                if self.describe_default is not None
                else self.default
            )
            result["default"] = json.loads(json.dumps(value, allow_nan=False))
        return result


@dataclass(frozen=True)
class NativeAdapterSpec:
    """A lazy policy constructor and its explicit JSON surface.

    Constructors must only assemble an adapter; clients start at reset/infer.
    Keep defaults consistent with the constructor in the adapter's own tests.
    """

    constructor: Callable[..., Policy]
    resource: str
    parameters: Mapping[str, ConfigField]

    def __post_init__(self) -> None:
        if not callable(self.constructor) or not self.resource.isidentifier():
            raise ValueError("adapter needs a constructor and a resource name")
        if any(
            not isinstance(name, str) or not name or not isinstance(spec, ConfigField)
            for name, spec in self.parameters.items()
        ):
            raise TypeError("adapter parameters require named ConfigField values")
        reserved = {"identity", "input_transform", "runtime", "client_factory"}
        if (
            self.resource in {"identity", "input_transform"}
            or (reserved | {self.resource}) & self.parameters.keys()
        ):
            raise ValueError(
                "config fields cannot override identity/resources/callbacks"
            )
        object.__setattr__(self, "parameters", MappingProxyType(dict(self.parameters)))

    def schema(self, name: str) -> dict[str, object]:
        return {
            "schema": "robotactile.native-config.v1",
            "model": name,
            "resource": self.resource,
            "parameters": {k: v.describe() for k, v in self.parameters.items()},
            "identity_fields": [f.name for f in fields(PolicyIdentity)],
        }

    def decode(self, cfg: AdapterConfig) -> tuple[PolicyIdentity, dict[str, object]]:
        options = cfg.options
        if set(options) != {"identity", "parameters"}:
            raise ValueError("native config requires identity and parameters only")
        if not isinstance(options["identity"], dict) or not isinstance(
            options["parameters"], dict
        ):
            raise ValueError("identity and parameters must be objects")
        parameters = options["parameters"]
        unknown = parameters.keys() - self.parameters.keys()
        missing = {
            name
            for name, spec in self.parameters.items()
            if spec.default is MISSING and name not in parameters
        }
        if unknown or missing:
            raise ValueError(
                f"{cfg.name} configuration: unknown={sorted(unknown)}, missing={sorted(missing)}"
            )
        try:
            identity = PolicyIdentity(**options["identity"])
            decoded = {
                name: self.parameters[name].decode(value)
                if self.parameters[name].decode is not None
                else value
                for name, value in parameters.items()
            }
        except (TypeError, ValueError) as exc:
            raise ValueError(f"{cfg.name} configuration: {exc}") from exc
        return identity, decoded
