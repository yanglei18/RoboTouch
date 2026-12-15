"""Bounded publication subprocesses; they never open or change the ledger."""

from __future__ import annotations

import importlib
import multiprocessing
import time
from contextlib import suppress
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from robotactile.artifacts import ArtifactStore, PublishedAttempt
from robotactile.protocol import FrozenProtocol
from robotactile.results import CleanupReceipt, ExecutionBinding


_PHASES = ("queued", "recover", "stage", "copy", "hash", "validate", "metadata", "commit")


@dataclass(frozen=True)
class ValidatorFactory:
    """Trusted controller configuration, never derived from worker artifacts."""

    module: str
    qualname: str
    kwargs: dict[str, Any] = field(default_factory=dict)

    def build(self):
        factory = importlib.import_module(self.module)
        for component in self.qualname.split("."):
            factory = getattr(factory, component)
        return factory(**self.kwargs)


@dataclass(frozen=True)
class PublishSpec:
    protocol: FrozenProtocol
    binding: ExecutionBinding
    source: Path | None
    receipt: CleanupReceipt


@dataclass(frozen=True)
class PublishOutcome:
    binding_sha256: str
    published: PublishedAttempt | None = None
    error: str | None = None
    error_type: str | None = None
    error_errno: int | None = None
    # Advisory worker-local wall time, never part of the scientific package.
    phase_seconds: dict[str, float] = field(default_factory=dict)


def _run(connection, config, validator, factory, progress):
    phase_seconds: dict[str, float] = {}
    active_phase = "queued"
    phase_started = 0.0

    def report(phase: str, byte_delta: int) -> None:
        nonlocal active_phase, phase_started
        phase_id = _PHASES.index(phase)
        previous_phase = int(progress[0])
        if previous_phase == phase_id and byte_delta == 0:
            return
        now = time.time()
        monotonic_now = time.monotonic()
        if active_phase != phase:
            phase_seconds[active_phase] = (
                phase_seconds.get(active_phase, 0.0) + monotonic_now - phase_started
            )
            active_phase, phase_started = phase, monotonic_now
        if previous_phase != phase_id:
            progress[4] = now
        progress[3] += byte_delta
        progress[1] = now
        progress[5] = monotonic_now
        progress[0] = phase_id

    def timings() -> dict[str, float]:
        elapsed = dict(phase_seconds)
        elapsed[active_phase] = (
            elapsed.get(active_phase, 0.0) + time.monotonic() - phase_started
        )
        return elapsed

    try:
        store = ArtifactStore(
            **config,
            validator=factory.build() if factory is not None else validator,
            progress=report,
        )
        while True:
            spec = connection.recv()
            if spec is None:
                return
            phase_seconds = {}
            active_phase, phase_started = "queued", time.monotonic()
            try:
                published = store.recover(spec.protocol, spec.binding)
                if published is None:
                    published = store.publish(
                        spec.protocol, spec.binding, spec.source, spec.receipt
                    )
                outcome = PublishOutcome(
                    spec.binding.sha256, published, phase_seconds=timings()
                )
            except Exception as exc:
                outcome = PublishOutcome(
                    spec.binding.sha256,
                    error=str(exc),
                    error_type=type(exc).__name__,
                    error_errno=getattr(exc, "errno", None),
                    phase_seconds=timings(),
                )
            connection.send(outcome)
    except (EOFError, BrokenPipeError):
        pass
    finally:
        connection.close()


@dataclass
class _Worker:
    process: Any = None
    connection: Any = None
    spec: PublishSpec | None = None
    progress: Any = None


class Publisher:
    """Persistent bounded workers with one spec each and nonblocking polling.

    The default spawn context does not inherit controller threads or ledger
    descriptors. A top-level pickleable validator can be used directly in local
    tests; configured factories support validators with nonpickleable state.
    Durable retry/outbox ownership belongs to the caller. Killing this process
    preserves its staging snapshot and reservation for explicit same-binding
    recovery; publication never deletes failed evidence.
    """

    def __init__(
        self, store: ArtifactStore, *, validator_factory=None, max_workers: int = 1
    ):
        if type(max_workers) is not int or max_workers < 1:
            raise ValueError("max_workers must be a positive integer")
        self._config = {
            "root": store.root,
            "validator_sha256": store.validator_sha256,
            "max_files": store.max_files,
            "max_bytes": store.max_bytes,
            "budget": store.budget,
        }
        self._validator = store.validator if validator_factory is None else None
        self._factory = validator_factory
        self._workers = [_Worker() for _ in range(max_workers)]
        self._poll_cursor = 0
        self._closed = False

    @property
    def inflight(self) -> PublishSpec | None:
        return next(iter(self.inflight_specs), None)

    @property
    def inflight_specs(self) -> tuple[PublishSpec, ...]:
        return tuple(worker.spec for worker in self._workers if worker.spec is not None)

    @property
    def inflight_status(self) -> tuple[dict, ...]:
        """Advisory lock-free observations, never completion or scientific evidence.

        Only the child reports stage changes and completed copy/hash chunks.
        processed_bytes counts work across all passes, not package size. Shared
        values can straddle an update; reads never wait on a dead child's lock.
        """
        now = time.monotonic()
        rows = []
        for worker in self._workers:
            if worker.spec is None:
                continue
            phase, last, started, processed, phase_started, monotonic_last = (
                tuple(worker.progress)
            )
            rows.append({
                "binding_sha256": worker.spec.binding.sha256,
                "pid": worker.process.pid if worker.process is not None else None,
                "phase": _PHASES[int(phase)],
                "started_at": started,
                "phase_started_at": phase_started,
                "last_progress_at": last,
                "processed_bytes": int(processed),
                "no_progress_seconds": max(0.0, now - monotonic_last),
            })
        return tuple(rows)

    @property
    def available_slots(self) -> int:
        return 0 if self._closed else len(self._workers) - len(self.inflight_specs)

    @property
    def closed(self) -> bool:
        return self._closed and all(worker.process is None for worker in self._workers)

    def start(self, spec: PublishSpec) -> bool:
        if self._closed:
            raise RuntimeError("publisher is closed")
        if not isinstance(spec, PublishSpec):
            raise TypeError("typed PublishSpec required")
        if any(
            item.binding.sha256 == spec.binding.sha256 for item in self.inflight_specs
        ):
            return False
        worker = next((worker for worker in self._workers if worker.spec is None), None)
        if worker is None:
            return False
        if worker.process is not None and not worker.process.is_alive():
            self._dispose([worker])
        if worker.process is None:
            context = multiprocessing.get_context("spawn")
            parent, child = context.Pipe()
            # One writer per inflight spec; no semaphore that a killed child
            # could leave locked, and no progress messages filling the pipe.
            progress = context.RawArray("d", 6)
            process = context.Process(
                target=_run,
                args=(child, self._config, self._validator, self._factory, progress),
                name="robotactile-publisher",
            )
            try:
                process.start()
            except BaseException:
                parent.close()
                child.close()
                raise
            child.close()
            worker.process, worker.connection = process, parent
            worker.progress = progress
        now = time.time()
        worker.progress[:] = (0, now, now, 0, now, time.monotonic())
        worker.spec = spec
        # poll returns the matching attempt error, allowing durable retry.
        with suppress(BrokenPipeError, EOFError, OSError):
            worker.connection.send(spec)
        return True

    def poll(self) -> PublishOutcome | None:
        for offset in range(len(self._workers)):
            index = (self._poll_cursor + offset) % len(self._workers)
            worker = self._workers[index]
            if worker.spec is None:
                continue
            try:
                outcome = (
                    worker.connection.recv()
                    if worker.connection is not None and worker.connection.poll()
                    else None
                )
            except (EOFError, OSError):
                outcome = None
            if outcome is not None:
                if (
                    not isinstance(outcome, PublishOutcome)
                    or outcome.binding_sha256 != worker.spec.binding.sha256
                ):
                    raise ValueError("publisher returned cross-attempt receipt")
                worker.spec = None
                self._poll_cursor = (index + 1) % len(self._workers)
                return outcome
            if not worker.process.is_alive():
                outcome = PublishOutcome(
                    worker.spec.binding.sha256,
                    error=f"publisher exited with code {worker.process.exitcode}",
                    error_type="PublisherExited",
                )
                self._dispose([worker])
                self._poll_cursor = (index + 1) % len(self._workers)
                return outcome
        return None

    def _dispose(self, workers: list[_Worker]) -> None:
        for worker in workers:
            if worker.connection is not None:
                worker.connection.close()
                worker.connection = None
        # Each phase has one shared deadline, not one timeout per subprocess.
        for action, budget in ((None, 0.1), ("terminate", 1), ("kill", 1)):
            for worker in workers:
                if action and worker.process is not None and worker.process.is_alive():
                    getattr(worker.process, action)()
            deadline = time.monotonic() + budget
            for worker in workers:
                if worker.process is not None:
                    worker.process.join(timeout=max(0, deadline - time.monotonic()))
        blocked = []
        for worker in workers:
            if worker.process is not None:
                if worker.process.is_alive():
                    blocked.append(str(worker.process.pid))
                    continue
                worker.process.close()
            worker.process = worker.spec = None
            worker.progress = None
        if blocked:
            raise RuntimeError(
                f"publisher PID {', '.join(blocked)} remains alive after TERM and KILL; "
                "OS cleanup is blocked; process handle and pending evidence retained"
            )

    def close(self) -> None:
        if self._closed and all(worker.process is None for worker in self._workers):
            return
        self._closed = True
        for worker in self._workers:
            if (
                worker.process is not None
                and worker.process.is_alive()
                and worker.spec is None
                and worker.connection is not None
            ):
                with suppress(BrokenPipeError, OSError):
                    worker.connection.send(None)
        self._dispose(self._workers)
