"""Local 120 Hz UniVTAC insert_hole binding for a trusted QPOS8 policy factory."""

from __future__ import annotations

import os
from collections.abc import Iterator
from contextlib import contextmanager
from importlib import import_module
from pathlib import Path

from robotouch import Benchmark
from robotouch.integrations.univtac_backend import build_univtac_backend_config
from robotouch.sdk._univtac import local_univtac


@contextmanager
def build_benchmark() -> Iterator[Benchmark]:
    required = ("ROBOTOUCH_ASSETS", "UNIVTAC_ROOT", "ROBOTOUCH_RUNTIME", "ROBOTOUCH_POLICY")
    missing = [name for name in required if not os.environ.get(name, "").strip()]
    if missing:
        raise ValueError(
            f"Set {', '.join(missing)} before running insert_hole. See examples/real_task/README.md."
        )
    assets = Path(os.environ["ROBOTOUCH_ASSETS"]).expanduser().resolve(strict=True)
    upstream = Path(os.environ["UNIVTAC_ROOT"]).expanduser().resolve(strict=True)
    work = Path(os.environ["ROBOTOUCH_RUNTIME"]).expanduser().resolve()
    config = build_univtac_backend_config("insert_hole")

    module, sep, name = os.environ["ROBOTOUCH_POLICY"].partition(":")
    if not sep or not module or not name.isidentifier():
        raise ValueError("Set ROBOTOUCH_POLICY to a trusted module:factory")
    make_policy = getattr(import_module(module), name)
    if not callable(make_policy):
        raise TypeError("The policy factory must accept a ResourceScope")

    with local_univtac(config, make_policy, assets=assets, upstream=upstream, work=work) as suite:
        yield suite
