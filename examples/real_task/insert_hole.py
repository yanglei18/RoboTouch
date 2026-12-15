"""Local 120 Hz UniVTAC insert_hole binding for a trusted QPOS8 policy factory."""

from __future__ import annotations

import os
from collections.abc import Iterator
from contextlib import contextmanager
from importlib import import_module
from pathlib import Path

from robotouch import Benchmark, api
from robotouch.integrations.univtac import launch_univtac_app_host
from robotouch.integrations.univtac_backend import (
    UniVTACIsaacBackend,
    build_univtac_backend_config,
)
from robotouch.integrations.univtac_backend.preflight import check_native_dependencies
from robotouch.integrations.univtac_requests.contracts import production_univtac_launcher_args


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

    app = api.ResourceScope()
    host = None
    launch_attempted = False

    class Episode:
        backend_id = UniVTACIsaacBackend.backend_id
        action_spec = config.action_spec
        success_predicate_id = config.task.success_predicate_id

        def __init__(self, scope: api.ResourceScope):
            self.scope = scope
            self.runtime = None

        def reset(self, context: api.PolicyEpisodeContext) -> api.ResetReceipt:
            nonlocal host, launch_attempted
            if self.runtime is not None:
                raise RuntimeError("Use a fresh task lease for every episode")
            if host is None:
                if launch_attempted:
                    raise RuntimeError("UniVTAC launch failed earlier in this process")
                launch_attempted = True
                check_native_dependencies()
                host = launch_univtac_app_host(
                    config, scope=app, upstream_root=upstream,
                    initial_seed=context.initial_seed,
                    launcher_args=production_univtac_launcher_args(),
                )
            self.runtime = host.create_runtime(
                runtime_dir=work / context.episode_id,
                initial_seed=context.initial_seed,
            )
            # The episode owns the lease even if handshake validation raises.
            self.backend = self.scope.own(
                UniVTACIsaacBackend(config, self.runtime, owns_runtime=False)
            )
            return self.backend.reset(context)

        def observe(self):
            return self.backend.observe()

        def execute(self, actions):
            return self.backend.execute(actions)

        def close(self):
            if self.runtime is not None:
                self.runtime.close_runtime()

    try:
        suite = Benchmark(
            model=make_policy,
            env=Episode,
            task=config.task.task_id,
            assets=assets,
            instruction=config.task.prompt,
            action_spec=config.action_spec,
        )
        if suite.task_profiles != {"insert_hole": "120hz"}:
            raise ValueError("This binding requires the 120 Hz insert_hole task assets")
        yield suite
    finally:
        app.close()
        if app.cleanup_errors:
            raise RuntimeError("UniVTAC shutdown failed: " + "; ".join(app.cleanup_errors))
