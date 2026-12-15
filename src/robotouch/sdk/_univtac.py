"""One local UniVTAC task per app. Import the simulator only at the first reset."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from robotouch import Benchmark, api
from robotouch.integrations.univtac import launch_univtac_app_host
from robotouch.integrations.univtac_backend import UniVTACIsaacBackend
from robotouch.integrations.univtac_backend.contracts import UniVTACBackendConfig
from robotouch.integrations.univtac_backend.preflight import check_native_dependencies
from robotouch.integrations.univtac_requests.contracts import production_univtac_launcher_args

from .suite import PolicyFactory


@contextmanager
def local_univtac(
    config: UniVTACBackendConfig, make_policy: PolicyFactory, *,
    assets: Path, upstream: Path, work: Path,
) -> Iterator[Benchmark]:
    """Share one host while giving every episode a fresh model and task lease."""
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
        if suite.task_profiles != {config.task.task_id: "120hz"}:
            raise ValueError(f"This binding requires the 120 Hz {config.task.task_id} task assets")
        yield suite
    finally:
        app.close()
        if app.cleanup_errors:
            raise RuntimeError("UniVTAC shutdown failed: " + "; ".join(app.cleanup_errors))
