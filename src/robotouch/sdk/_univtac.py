"""One local UniVTAC task per app. Import the simulator only at the first reset."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from robotouch import Benchmark, api
from robotouch.integrations.univtac import ObservedBackend, launch_univtac_app_host
from robotouch.integrations.univtac_backend import UniVTACIsaacBackend
from robotouch.integrations.univtac_backend.contracts import UniVTACBackendConfig
from robotouch.integrations.univtac_backend.pairing import UniVTACPairedResetCoordinator
from robotouch.integrations.univtac_backend.preflight import check_native_dependencies
from robotouch.integrations.univtac_requests.contracts import production_univtac_launcher_args

from .suite import PolicyFactory


@contextmanager
def local_univtac(
    config: UniVTACBackendConfig, make_policy: PolicyFactory, *,
    assets: Path, upstream: Path, work: Path,
) -> Iterator[Benchmark]:
    """Share one app per task and one native snapshot per seed."""
    app = api.ResourceScope()
    host = None
    runtime = None
    coordinator = None
    launch_attempted = False

    class Episode:
        backend_id = UniVTACIsaacBackend.backend_id
        action_spec = config.action_spec
        success_predicate_id = config.task.success_predicate_id

        def __init__(self, scope: api.ResourceScope):
            self.scope = scope
            self.backend = None

        def reset(self, context: api.PolicyEpisodeContext) -> api.ResetReceipt:
            nonlocal host, launch_attempted, runtime, coordinator
            if self.backend is not None:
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
            # Rebuilding the scene per condition changes the initial rendered frame.
            # The native coordinator verifies physical state before replaying Clean.
            if runtime is None or runtime.construction_seed != context.initial_seed:
                if runtime is not None:
                    runtime.close_runtime()
                    coordinator = None
                    runtime = None
                runtime = host.create_runtime(
                    runtime_dir=work / context.episode_id,
                    initial_seed=context.initial_seed,
                )
                coordinator = UniVTACPairedResetCoordinator(config, runtime)
            self.backend = ObservedBackend(
                UniVTACIsaacBackend(
                    config, runtime, owns_runtime=False, reset_coordinator=coordinator
                ),
                self.scope, capture_task_checks=False, reset_coordinator=coordinator,
            )
            return self.backend.reset(context)

        def observe(self):
            return self.backend.observe()

        def execute(self, actions):
            return self.backend.execute(actions)

        def close(self):
            if self.backend is not None:
                self.backend.close()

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
