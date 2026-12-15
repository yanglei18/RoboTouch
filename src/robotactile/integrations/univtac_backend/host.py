"""Reusable Isaac application ownership for isolated UniVTAC task runtimes."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from typing import Optional

from robotactile.integrations.univtac_backend.backend import UniVTACTaskRuntime
from robotactile.integrations.univtac_backend.contracts import UniVTACContractError

StageObserver = Callable[[str], None]
TaskRuntimeFactory = Callable[
    [Path, int, Optional[StageObserver]],
    UniVTACTaskRuntime,
]
TaskRuntimeFinalizer = Callable[
    [UniVTACTaskRuntime, Optional[StageObserver]],
    None,
]
TaskReconstructionBarrier = Callable[[Optional[StageObserver]], None]


class UniVTACSimulationAppHost:
    """Own one SimulationApp while leasing one isolated task runtime at a time.

    The host deliberately does not reuse a task.  Closing a leased runtime closes
    only that task and releases the lease; closing the host closes the application.
    Construction/teardown failure makes the host unusable. Its scope closes it
    after the engine records the failure, never during construction unwinding.
    """

    def __init__(
        self,
        *,
        task_runtime_factory: TaskRuntimeFactory,
        close_application: Optional[Callable[[], None]] = None,
        task_runtime_finalizer: Optional[TaskRuntimeFinalizer] = None,
        task_reconstruction_barrier: Optional[TaskReconstructionBarrier] = None,
    ) -> None:
        if not callable(task_runtime_factory):
            raise TypeError("host callbacks must be callable")
        for callback, name in (
            (close_application, "close_application"),
            (task_runtime_finalizer, "task_runtime_finalizer"),
            (task_reconstruction_barrier, "task_reconstruction_barrier"),
        ):
            if callback is not None and not callable(callback):
                raise TypeError(f"{name} must be callable")
        self._task_runtime_factory = task_runtime_factory
        self._close_application = close_application
        self._task_runtime_finalizer = task_runtime_finalizer
        self._task_reconstruction_barrier = task_reconstruction_barrier
        self._active_token: Optional[object] = None
        self._active_close: Optional[Callable[[], None]] = None
        self._active_runtime: Optional[UniVTACTaskRuntime] = None
        self._active_observer: Optional[StageObserver] = None
        self._runtime_count = 0
        self._closed = False
        self._broken = False

    def register_application_close(self, close: Callable[[], None]) -> None:
        """Acquire the app before imports or native preparation can fail."""
        if self._closed or self._broken or self._close_application is not None:
            raise UniVTACContractError("application already owned or host unavailable")
        if not callable(close):
            raise TypeError("application close must be callable")
        self._close_application = close

    def register_task_close(self, close: Callable[[], None]) -> None:
        """Own a constructed task before later hooks/handshake can fail."""
        if self._closed or self._broken or self._active_close is not None:
            raise UniVTACContractError("cannot register a task on an unavailable host")
        if not callable(close):
            raise TypeError("task close must be callable")
        self._active_close = close

    @property
    def broken(self) -> bool:
        return self._broken

    @property
    def closed(self) -> bool:
        return self._closed

    @property
    def active(self) -> bool:
        return self._active_token is not None

    @property
    def runtime_count(self) -> int:
        return self._runtime_count

    def create_runtime(
        self,
        *,
        runtime_dir: Path,
        initial_seed: int,
        stage_observer: Optional[StageObserver] = None,
    ) -> UniVTACTaskRuntime:
        """Create one task-local runtime without transferring app ownership."""

        if self._closed:
            raise UniVTACContractError(
                "closed UniVTAC app host cannot create a runtime"
            )
        if self._broken:
            raise UniVTACContractError(
                "failed UniVTAC app host cannot create a runtime"
            )
        if self._close_application is None:
            raise UniVTACContractError("UniVTAC app host has no application")
        if self._active_token is not None or self._active_close is not None:
            raise UniVTACContractError(
                "UniVTAC app host already has an active task runtime"
            )
        if not isinstance(runtime_dir, Path):
            raise TypeError("runtime_dir must be a pathlib.Path")
        if isinstance(initial_seed, bool) or not isinstance(initial_seed, int):
            raise UniVTACContractError("initial seed must be an integer")
        if initial_seed < 0:
            raise UniVTACContractError("initial seed must be non-negative")
        if stage_observer is not None and not callable(stage_observer):
            raise TypeError("stage_observer must be callable")

        self._active_observer = stage_observer
        try:
            if (
                self._runtime_count > 0
                and self._task_reconstruction_barrier is not None
            ):
                self._task_reconstruction_barrier(stage_observer)
            runtime = self._task_runtime_factory(
                runtime_dir.resolve(),
                initial_seed,
                stage_observer,
            )
        except BaseException:
            self._broken = True
            raise
        if not isinstance(runtime, UniVTACTaskRuntime):
            self._broken = True
            raise TypeError("task runtime factory returned an invalid runtime")

        if self._active_close is None:
            self.register_task_close(runtime.close_runtime)
        elif self._active_close is not runtime.close_runtime:
            self._broken = True
            raise UniVTACContractError("runtime replaced the registered task close")
        token = object()
        self._active_token = token
        self._active_runtime = runtime
        self._runtime_count += 1
        # The lease captures only the host/token, not another native owner.
        return replace(runtime, close_runtime=lambda: self._close_task(token))

    def _close_task(self, token: Optional[object] = None) -> None:
        if token is not None and token is not self._active_token:
            return
        close, self._active_close = self._active_close, None
        runtime, self._active_runtime = self._active_runtime, None
        observer, self._active_observer = self._active_observer, None
        task_error: Optional[BaseException] = None
        try:
            if runtime is not None and self._task_runtime_finalizer is not None:
                try:
                    self._task_runtime_finalizer(runtime, observer)
                except BaseException as error:
                    task_error = error
            if close is not None:
                try:
                    close()
                except BaseException as error:
                    if task_error is None:
                        task_error = error
            if task_error is not None:
                raise task_error
            if close is not None and observer is not None:
                observer("task_closed")
        except BaseException:
            self._broken = True
            raise
        finally:
            self._active_token = None

    def close(self) -> None:
        """Close an active task first, then close the shared application once."""

        if self._closed:
            return
        self._closed = True
        task_error: Optional[BaseException] = None
        close_application, self._close_application = self._close_application, None
        try:
            self._close_task()
        except BaseException as error:
            task_error = error
        # These closures may retain imported native resources; the closed host
        # must not keep old tasks/apps alive while a batch continues.
        self._task_runtime_factory = None
        self._task_runtime_finalizer = None
        self._task_reconstruction_barrier = None
        try:
            if close_application is not None:
                close_application()
        except BaseException:
            if task_error is None:
                raise
        if task_error is not None:
            raise task_error
