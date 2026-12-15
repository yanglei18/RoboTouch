"""Lazy built-in catalog and explicit third-party adapter construction."""

from __future__ import annotations

from collections.abc import Mapping
from importlib import import_module

from robotactile.adapter_config import NativeAdapterSpec
from robotactile.model_support.closed_loop.contracts import PolicyIdentity
from robotactile.model_support.closed_loop.interfaces import ClosedLoopPolicy as Policy
from robotactile.registry import AdapterConfig, Registry

# Catalog only. Each module owns CONFIG, including fields and typed decoding.
NATIVE_ADAPTERS = {
    "act": "univtac_official_act",
    "n0_twam": "n0_official",
    "n0_vtla": "n0_vtla",
    "dream_tac": "dream_tac",
    "ftp1": "ftp1_policy",
}


def _spec(
    name: str, adapters: Mapping[str, NativeAdapterSpec] | None
) -> NativeAdapterSpec:
    catalog = NATIVE_ADAPTERS if adapters is None else adapters
    if name not in catalog:
        raise ValueError(f"unknown native model: {name}; available={sorted(catalog)}")
    if adapters is not None:
        return adapters[name]
    return import_module(
        "robotactile.model_support.policies." + NATIVE_ADAPTERS[name]
    ).CONFIG


def native_config_schema(
    name: str, *, adapters: Mapping[str, NativeAdapterSpec] | None = None
) -> dict[str, object]:
    """Describe fields without constructing a policy or starting a runtime."""
    return _spec(name, adapters).schema(name)


def decode_native_config(
    cfg: AdapterConfig, *, adapters: Mapping[str, NativeAdapterSpec] | None = None
) -> tuple[PolicyIdentity, dict[str, object]]:
    """Decode explicit fields without inserting defaults or rewriting config/hash."""
    return _spec(cfg.name, adapters).decode(cfg)


def native_registry(
    resources: Mapping[str, object],
    *,
    adapters: Mapping[str, NativeAdapterSpec] | None = None,
) -> Registry[Policy]:
    """Inject runtime resources. Explicit adapters replace the built-in catalog.

    Custom code is registered by the caller, never imported from JSON or scanned.
    Ordinary Registry.register remains available for factories without this envelope.
    """
    registry: Registry[Policy] = Registry()
    # Snapshot caller mappings so registration cannot change during a batch.
    resources = dict(resources)
    adapters = None if adapters is None else dict(adapters)

    def factory_for(name: str):
        def create(cfg: AdapterConfig) -> Policy:
            if name not in resources:
                raise ValueError(f"explicit runtime resource required for {name}")
            spec = _spec(name, adapters)
            identity, parameters = spec.decode(cfg)
            return spec.constructor(
                identity=identity, **{spec.resource: resources[name]}, **parameters
            )

        return create

    for name in NATIVE_ADAPTERS if adapters is None else adapters:
        registry.register(name)(factory_for(name))
    return registry
