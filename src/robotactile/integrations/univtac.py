"""UniVTAC resource acquisition using explicitly supplied native factories.

The integration owns startup order and cleanup, not a particular checkout or
its types. Factories return the public SimulationBackend contract. Historical
RoboTactile objects are translated only by the optional robotactile.compat
bridge; a new integration never needs that bridge or the old repository.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import replace
from pathlib import Path
from typing import Protocol

from robotactile.integrations.univtac_backend import backend as native_backend
from robotactile.integrations.univtac_backend.contracts import UniVTACBackendConfig
from robotactile.integrations.univtac_backend.factory import launch_univtac_app_host
from robotactile.integrations.univtac_backend.pairing import (
    UniVTACPairedResetCoordinator,
)
from robotactile.integrations.univtac_backend.preflight import check_native_dependencies
from robotactile.integrations.univtac_evidence import (
    LiftBottleCheckCapture,
    UniVTACExecutionCapture,
)
from robotactile.kernel.contracts import Array, EvaluationRecord, canonical_hash
from robotactile.model_support.closed_loop.contracts import (
    ExecutionBatch,
    PolicyEpisodeContext,
    ResetReceipt,
)
from robotactile.model_support.closed_loop.interfaces import SimulationBackend
from robotactile.resources import ResourceScope


class ObservedBackend:
    """Borrow a scope-owned backend; close only its passive capture hooks.

    No record conversion, extra observation, success check or action is added.
    The owning scope closes hooks before backend/task/app, including on failure.
    """

    def __init__(
        self,
        backend: SimulationBackend,
        scope: ResourceScope,
        capture_task_checks: bool,
        reset_coordinator: UniVTACPairedResetCoordinator | None = None,
    ) -> None:
        self._backend = scope.own(backend)
        self.backend_id = backend.backend_id
        self.action_spec = backend.action_spec
        self.success_predicate_id = backend.success_predicate_id
        self.task_capture = None
        self.execution_capture = None
        self.reset_coordinator = reset_coordinator
        if capture_task_checks:
            self.task_capture = LiftBottleCheckCapture(
                backend._runtime.task, self.success_predicate_id
            )
            try:
                self.execution_capture = UniVTACExecutionCapture(backend._runtime.task)
            except BaseException:
                self.task_capture.close()
                raise

    def reset(self, context: PolicyEpisodeContext) -> ResetReceipt:
        receipt = self._backend.reset(context)
        if self.reset_coordinator is None:
            return receipt
        return replace(
            receipt,
            diagnostics={
                **receipt.diagnostics,
                "paired_reset": self.reset_coordinator.receipt().to_dict(),
            },
        )

    def observe(self) -> EvaluationRecord:
        return self._backend.observe()

    def execute(self, actions: Array) -> ExecutionBatch:
        return self._backend.execute(actions)

    def close(self) -> None:
        try:
            if self.execution_capture is not None:
                self.execution_capture.close()
        finally:
            if self.task_capture is not None:
                self.task_capture.close()


class AppHost(Protocol):
    """A caller-selected app host owns its simulator runtime, including close."""

    def create_runtime(
        self,
        *,
        runtime_dir: Path,
        initial_seed: int,
        stage_observer: Callable[[str], None],
    ) -> object: ...

    def close(self) -> None: ...


class PairedSession:
    """One group owns one service/task/app; episodes own non-owning leases.

    Construction is CPU-only. All native acquisition remains lazy. A failed
    acquisition is retained for group close and external supervisor recovery.
    """

    def __init__(self, options: dict) -> None:
        if options:
            raise ValueError("paired session has no configurable reset semantics")
        self.scope = ResourceScope()
        self.coordinator: UniVTACPairedResetCoordinator | None = None
        self._runtime = None
        self._identity = None
        self._service_started = False
        self._service = None
        self._service_failure: BaseException | None = None
        self._closed = False
        self._lease = None

    def start_service(
        self, before_backend: Callable[[ResourceScope], object]
    ) -> object:
        """Return the same borrowed service handle to every episode assembly.

        The factory registers ownership in the group scope before returning.
        A startup failure poisons this session: recovery needs a new attempt,
        not a second acquisition alongside a possibly still-owned process.
        """
        if self._closed:
            raise RuntimeError("paired session is closed")
        if self._service_failure is not None:
            raise RuntimeError(
                "paired service startup previously failed"
            ) from self._service_failure
        if not self._service_started:
            try:
                self._service = before_backend(self.scope)
            except BaseException as exc:
                self._service_failure = exc
                raise
            self._service_started = True
        return self._service

    def runtime(
        self,
        config: UniVTACBackendConfig,
        launch_host: Callable[[], AppHost],
        runtime_dir: Path,
        initial_seed: int,
        stage_observer: Callable[[str], None],
        assembly_sha256: str,
    ):
        if self._closed:
            raise RuntimeError("paired session is closed")
        if self._lease is not None and not self._lease._closed:
            raise RuntimeError("previous paired backend lease is still open")
        identity = (config.sha256, initial_seed, assembly_sha256)
        if self._identity is not None and identity != self._identity:
            raise ValueError("paired native configuration or construction seed changed")
        if self._runtime is None:
            self._identity = identity
            host = self.scope.own(launch_host())
            self._runtime = host.create_runtime(
                runtime_dir=runtime_dir,
                initial_seed=initial_seed,
                stage_observer=stage_observer,
            )
            self.coordinator = UniVTACPairedResetCoordinator(config, self._runtime)
        return self._runtime

    def close(self) -> None:
        self._closed = True
        self.scope.close()
        if self.scope.cleanup_errors:
            raise RuntimeError("; ".join(self.scope.cleanup_errors))


def create_native_backend(
    scope: ResourceScope,
    *,
    config: UniVTACBackendConfig,
    upstream_root: Path,
    initial_seed: int,
    launcher_args: Mapping[str, object],
    device: str,
    action_execution_contract: str,
    runtime_dir: Path,
    success_predicate_id: str,
    stage_observer: Callable[[str], None],
    capture_task_checks: bool = False,
    paired_session: PairedSession | None = None,
) -> ObservedBackend:
    """App-host → task → backend, using only installed benchmark code.

    The externally installed pinned UniVTAC/Isaac runtime is still required.
    Model services are started by model resource factories before this call.
    """

    def launch_host():
        check_native_dependencies()
        return launch_univtac_app_host(
            config,
            scope=scope if paired_session is None else paired_session.scope,
            upstream_root=upstream_root,
            initial_seed=initial_seed,
            launcher_args=launcher_args,
            device=device,
            n0_action_execution_contract=action_execution_contract,
            stage_observer=stage_observer,
        )

    def make_backend(runtime, owner):
        pairing = (
            {}
            if paired_session is None
            else {"reset_coordinator": paired_session.coordinator}
        )
        backend = owner.own(
            native_backend.UniVTACIsaacBackend(
                config,
                runtime,
                owns_runtime=False,
                success_predicate_id=success_predicate_id,
                **pairing,
            )
        )
        if paired_session is not None:
            paired_session._lease = backend
        stage_observer("backend_observer_installation")
        return ObservedBackend(
            backend,
            owner,
            capture_task_checks,
            reset_coordinator=None
            if paired_session is None
            else paired_session.coordinator,
        )

    if paired_session is not None:
        runtime = paired_session.runtime(
            config,
            launch_host,
            runtime_dir,
            initial_seed,
            stage_observer,
            canonical_hash(
                {
                    "upstream_root": str(upstream_root.resolve()),
                    "launcher_args": dict(launcher_args),
                    "device": device,
                    "action_execution_contract": action_execution_contract,
                    "success_predicate_id": success_predicate_id,
                }
            ),
        )
        stage_observer("backend_contract_construction")
        return scope.own(make_backend(runtime, scope))

    return create_backend(
        scope,
        launch_host=launch_host,
        make_backend=make_backend,
        runtime_dir=runtime_dir,
        initial_seed=initial_seed,
        stage_observer=stage_observer,
    )


def create_backend(
    scope: ResourceScope,
    *,
    launch_host: Callable[[], AppHost],
    make_backend: Callable[[object, ResourceScope], SimulationBackend],
    runtime_dir: Path,
    initial_seed: int,
    stage_observer: Callable[[str], None],
) -> SimulationBackend:
    """Acquire host → runtime → backend without a rollout or hidden imports.

    Model services must be ready before this call. The supplied factories own
    native config, device, action and success contracts; this function neither
    selects nor changes them. make_backend must register partial resources with
    scope before conversion or hook installation can fail. The returned backend
    is owned here, deduplicated by ResourceScope when the engine owns it again.
    Construction failures are left for the engine to checkpoint before scope
    teardown; no eager native close hides the original failure.
    """
    host = scope.own(launch_host())
    runtime = host.create_runtime(
        runtime_dir=runtime_dir,
        initial_seed=initial_seed,
        stage_observer=stage_observer,
    )
    stage_observer("backend_contract_construction")
    return scope.own(make_backend(runtime, scope))
