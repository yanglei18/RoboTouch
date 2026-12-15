"""Single-node reference controller: explicit plans, one ledger, no model branches.

The command supports synthetic and explicit Clean engineering qualification. It is not a remote
scheduler, driver repair tool or a qualified real-model experiment launcher.
"""

from __future__ import annotations

import errno
import fcntl
import logging
import math
import os
import signal
import socket
import stat
import sys
import threading
import time
from collections.abc import Iterable
from concurrent.futures import Future, ThreadPoolExecutor, wait
from contextlib import suppress
from dataclasses import asdict, dataclass, replace
from functools import partial
from pathlib import Path

from robotactile.artifacts import (
    ArtifactStore,
    CapacityBlocked,
    PublishedAttempt,
    StorageBudget,
    read_json,
    write_json,
)
from robotactile.continuation import AcceptedIndex, plan_accepted_index
from robotactile.controller_status import completion_state, terminal_ready, work_drained
from robotactile.execution_identity import resolve_identity
from robotactile.ledger import LeaseConflict, Ledger
from robotactile.linux_executor import Limits, LinuxExecutor, Recipe
from robotactile.protocol import FrozenProtocol, content_hash, require_sha256
from robotactile.publisher import PublishOutcome, Publisher, PublishSpec, ValidatorFactory
from robotactile.results import CleanupReceipt, ExecutionBinding, ExecutionOwner
from robotactile.retry import RetryPolicy
from robotactile.runtime import PythonRuntime, load_runtimes
from robotactile.supervisor import AdmissionBlocked, NodeSupervisor, PairAdmissionWaiting
from robotactile.worker import load_component

_LOG = logging.getLogger(__name__)


@dataclass(frozen=True)
class Job:
    binding: ExecutionBinding
    gpu_uuid: str
    factory: str
    factory_sha256: str
    user: str | int | None = None
    slot: int = 0

    @property
    def lane_key(self) -> str:
        return self.gpu_uuid if self.slot == 0 else f"{self.gpu_uuid}#{self.slot}"

    def __post_init__(self):
        require_sha256(self.factory_sha256)
        Recipe((self.binding.runner_path,), "/", self.user)
        if not self.gpu_uuid.startswith("GPU-") or not self.factory:
            raise ValueError("explicit GPU UUID and runtime factory required")
        if type(self.slot) is not int or self.slot < 0:
            raise ValueError("slot must be a nonnegative integer")


def job_dict(job: Job) -> dict:
    """Preserve the serialized identity of legacy slot-zero jobs."""
    value = asdict(job)
    if job.slot == 0:
        value.pop("slot")
    return value


def _physical_uuid(lane_key: str) -> str:
    return lane_key.split("#", 1)[0]


def _lane_slot(lane_key: str) -> int:
    return int(lane_key.split("#", 1)[1]) if "#" in lane_key else 0


def _private(path: Path) -> None:
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    info = path.lstat()
    if (
        not stat.S_ISDIR(info.st_mode)
        or info.st_uid != os.geteuid()
        or stat.S_IMODE(info.st_mode) & 0o077
    ):
        raise ValueError("controller state must be an owned private directory")


class _LocalSupervision:
    """One local consumer per lane; neither the loop nor its mailbox uses Ledger."""

    def __init__(self, observe, *, interval: float = 1.0) -> None:
        self._observe = observe
        self._interval = interval
        self._condition = threading.Condition()
        self._stopped = False
        self._lanes: dict[str, dict] = {}
        self._threads: list[threading.Thread] = []

    def watch(self, node: NodeSupervisor, job: Job, owner: ExecutionOwner) -> None:
        if owner.binding_sha256 != job.binding.sha256 or owner.gpu_uuid != job.gpu_uuid:
            raise ValueError("local supervision requires the original job/owner")
        with self._condition:
            if self._stopped:
                raise RuntimeError("local supervision is closed")
            previous = self._lanes.get(job.lane_key)
            if previous is not None:
                if previous["owner"] == owner:
                    if previous["job"] != job or previous["node"] is not node:
                        raise ValueError("local supervision identity changed")
                    return
                if not previous["terminal"] or previous["waiter"] is not None:
                    raise AdmissionBlocked("previous local owner has not finished")
            self._lanes[job.lane_key] = {
                "node": node, "job": job, "owner": owner,
                "latest": None, "waiter": None, "terminal": False, "progress": None,
                "health": {"owner_sha256": owner.sha256, "last_success_monotonic": None,
                           "last_success_duration_s": None,
                           "observation_duration_s": None, "observation_error": None,
                           "last_worker_sequence": None, "consumed_sequence": None},
            }
            node.supervision_health[job.lane_key] = self._lanes[job.lane_key]["health"]
            if previous is None:
                thread = threading.Thread(
                    target=self._run, args=(job.lane_key,),
                    name=f"robotactile-local-{job.lane_key}", daemon=True,
                )
                self._threads.append(thread)
                thread.start()
            self._condition.notify_all()

    def sample(self, node: NodeSupervisor, job: Job, owner: ExecutionOwner) -> Future:
        self.watch(node, job, owner)
        with self._condition:
            lane = self._lanes[job.lane_key]
            if lane["waiter"] is not None:
                return lane["waiter"]
            future = Future()
            if lane["latest"] is None:
                lane["waiter"] = future
            else:
                self._deliver(future, lane["latest"])
                if lane["latest"][1] is None:
                    lane["progress"] = None
                if not lane["terminal"]:
                    lane["latest"] = None
            return future

    @staticmethod
    def _deliver(future: Future, value: tuple) -> None:
        result, error = value
        if not future.done():
            if error is not None:
                future.set_exception(error)
            else:
                future.set_result(result)

    def _run(self, gpu_uuid: str) -> None:
        while True:
            with self._condition:
                if self._stopped:
                    return
                lane = self._lanes[gpu_uuid]
                if lane["terminal"]:
                    self._condition.wait()
                    continue
            node, job, owner = lane["node"], lane["job"], lane["owner"]
            health = lane["health"]
            started = time.monotonic()
            health["observation_started_monotonic"] = started
            health["observation_error"] = None
            health["tick_error"] = None
            try:
                record = node.execution(owner, job.binding)
                health.update(
                    consumed_sequence=record["sequence"],
                    runtime_deadline=record["runtime_deadline"],
                    progress_deadline=record["progress_at"] + node.executor.limits.progress_s,
                    observed_node_monotonic=node.clock(),
                )
                record["_supervision_health"] = health
                if not record["launch_requested"]:
                    # Registration may precede an uncertain launch receipt;
                    # it grants no authority to launch or expire an idle owner.
                    result = (None, None, False)
                else:
                    result = self._observe(node, job, owner, record)
                if health["observation_error"] is None:
                    health["last_success_monotonic"] = time.monotonic()
                    health["last_success_duration_s"] = time.monotonic() - started
                value = (result, None)
            except Exception as exc:
                health["observation_error"] = type(exc).__name__
                health["last_error_class"] = type(exc).__name__
                health["last_error_monotonic"] = time.monotonic()
                value = (None, exc)
                # Observation transport/schema failures must never suppress the
                # independent deadline/cleanup tick. It revalidates authority.
                try:
                    receipt = node.tick(owner, launched_only=True)
                    if receipt is not None and receipt.verified:
                        value = ((receipt, None, True), None)
                except Exception as tick_error:
                    health["tick_error"] = type(tick_error).__name__
            finally:
                health["observation_duration_s"] = time.monotonic() - started
                if health["observation_error"] is not None:
                    health["last_error_class"] = health["observation_error"]
                    health["last_error_monotonic"] = time.monotonic()
            with self._condition:
                if self._stopped:
                    return
                # A lane cannot be replaced while its observer is active.
                assert self._lanes[gpu_uuid] is lane
                result, error = value
                if error is None:
                    if result[1] is not None:
                        lane["progress"] = result[1]
                    result = (result[0], lane["progress"], result[2])
                    value = (result, None)
                lane["terminal"] = bool(error is None and result[0] and result[0].verified)
                if lane["waiter"] is not None:
                    self._deliver(lane["waiter"], value)
                    if error is None:
                        lane["progress"] = None
                    lane["waiter"] = None
                    if lane["terminal"]:
                        lane["latest"] = value
                else:
                    previous = lane["latest"]
                    if previous and previous[1] is not None and not lane["terminal"]:
                        # Surface a failed local observation to the control loop.
                        pass
                    else:
                        lane["latest"] = value
                self._condition.wait(timeout=self._interval)

    def snapshot(self) -> dict:
        """Bounded diagnostic facts; no worker IO or coordinator calls."""
        with self._condition:
            return {gpu: dict(lane["health"]) for gpu, lane in self._lanes.items()}

    def close(self, timeout: float = 60.0) -> None:
        with self._condition:
            self._stopped = True
            for lane in self._lanes.values():
                if lane["waiter"] is not None:
                    lane["waiter"].cancel()
                    lane["waiter"] = None
            self._condition.notify_all()
        deadline = time.monotonic() + timeout
        for thread in self._threads:
            thread.join(max(0, deadline - time.monotonic()))
        if any(thread.is_alive() for thread in self._threads):
            # The controller lock must remain held until local IO has quiesced.
            raise RuntimeError("local supervision did not stop; controller ownership retained")


class BatchController:
    """Drive existing node APIs; no second job-state DB or scientific retry policy.

    Jobs are explicitly planned attempts, not instructions to repeat until success.
    A later attempt for a group is claimable only when the ledger's bounded retry
    policy permits it. Blocked groups are not silently regenerated.
    """

    def __init__(
        self,
        *,
        protocol: FrozenProtocol,
        state_dir: Path,
        exchange_dir: Path,
        jobs: tuple[Job, ...],
        nodes: dict[str, NodeSupervisor],
        store: ArtifactStore,
        retry: RetryPolicy | None = None,
        worker_runtime: PythonRuntime | None = None,
        accepted_index: AcceptedIndex | None = None,
        validator_factory: ValidatorFactory | None = None,
        queue_ledger=None,
        publication_workers: int = 2,
    ) -> None:
        self.protocol, self.state_dir, self.exchange_dir = (
            protocol,
            Path(state_dir),
            Path(exchange_dir),
        )
        self.jobs, self.nodes, self.store = jobs, nodes, store
        self.queue_ledger = queue_ledger
        self.protocols = (
            queue_ledger.protocols if queue_ledger else {protocol.sha256: protocol}
        )
        self.worker_runtime = worker_runtime
        self._worker_progress_paths: dict[str, Path] = {}
        self.accepted_index = accepted_index
        # Per-owner scheduling only; NodeSupervisor remains cleanup authority.
        # Restart intentionally drops timers so persisted fences get fresh evidence.
        self._cleanup_rechecks: dict[str, tuple[float, float]] = {}
        # Reporting watermarks are not cleanup authority. They only suppress
        # receipts already acknowledged, or explicitly rejected as stale.
        self._cleanup_reported: dict[str, CleanupReceipt] = {}
        self._pending_cleanup_reports: dict[str, CleanupReceipt] = {}
        self._admission_rechecks: dict[str, tuple[float, float]] = {}
        self._storage_waiting: set[str] = set()
        # One logical ledger writer. OS observations never access this connection.
        self._control_lock = threading.RLock()
        self._supervision = _LocalSupervision(self._observe)
        self._io = ThreadPoolExecutor(
            max_workers=len(nodes), thread_name_prefix="robotactile-node-io"
        )
        # Capacity transactions serialize in ArtifactStore. Keep their bounded
        # queue separate so slow storage cannot consume the device IO workers.
        self._admission_io = ThreadPoolExecutor(
            max_workers=1, thread_name_prefix="robotactile-admission-io"
        )
        self._inflight: dict[str, tuple[Job | None, str, Future]] = {}
        self._publication_outcomes = {}
        self._publication_calls = {}
        self._publication_uncertain = {}
        self._publication_preparations = {}
        self._publication_ready = set()
        self._publication_buffer_waiting = {}
        self._pending_releases = {}
        self._terminal_capacity_releases: set[str] = set()
        self._bound_owners = {}
        self._claimed_ready = set()
        self._uncertain_claims = {}
        self.publication_workers = publication_workers
        self.publisher = Publisher(
            store, validator_factory=validator_factory, max_workers=publication_workers
        )
        self._last_status = None
        self._ledger = None
        if accepted_index is not None:
            pending = set(accepted_index.pending(protocol.group_keys()))
            if any(job.binding.key not in pending for job in jobs):
                raise ValueError("cannot launch a historical accepted group")
        self.retry = retry or RetryPolicy()
        _private(self.state_dir)
        self.ledger_path = self.state_dir / "ledger.sqlite"
        if (not jobs and queue_ledger is None) or len(
            {j.binding.attempt_id for j in jobs}
        ) != len(jobs):
            raise ValueError("nonempty uniquely identified job plan required")
        node_roots = {n.root.resolve() for n in nodes.values()}
        node_ids = {n.node_id for n in nodes.values()}
        if len(node_roots) != 1 or len(node_ids) != 1:
            raise ValueError("single physical node and shared admission store required")
        physical = {}
        for job in jobs:
            if (
                worker_runtime is not None
                and worker_runtime.python != job.binding.runner_path
            ):
                raise ValueError(
                    "worker runtime python must match the immutable binding.runner_path"
                )
            if (
                job.binding.key
                not in self.protocols[job.binding.key.protocol_sha256].group_keys()
                or job.lane_key not in nodes
            ):
                raise ValueError("job is outside the frozen protocol or GPU pool")
            index = job.binding.gpu
            if physical.setdefault(job.gpu_uuid, index) != index:
                raise ValueError("one GPU UUID must have one local lane index")
            workspace = self.workspace(job)
            if job.binding.output_uri != str(workspace / "output"):
                raise ValueError(
                    "binding output must match the isolated attempt workspace"
                )
        if len(set(physical.values())) != len(physical):
            raise ValueError("different GPU UUIDs cannot alias one lane index")
        for protected in (self.state_dir, self.store.root, *node_roots):
            if protected.resolve().is_relative_to(
                self.exchange_dir.resolve()
            ) or self.exchange_dir.resolve().is_relative_to(protected.resolve()):
                raise ValueError(
                    "worker exchange and protected controller state must be disjoint"
                )
        self._lock_fd = os.open(
            self.state_dir / "controller.lock",
            os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW,
            0o600,
        )
        try:
            fcntl.flock(self._lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            document = {
                "protocol": protocol.document,
                "jobs": [job_dict(j) for j in jobs],
                "validator_sha256": store.validator_sha256,
                "retry": {
                    **asdict(self.retry),
                    "retryable_codes": sorted(self.retry.retryable_codes),
                },
                "exchange_dir": str(self.exchange_dir),
                "store_root": str(store.root),
                "node": {
                    "id": next(iter(node_ids)),
                    "root": str(next(iter(node_roots))),
                },
                "policies": {
                    _physical_uuid(uuid): n.executor.limits.sha256 for uuid, n in nodes.items()
                },
            }
            if queue_ledger is not None:
                document["queue_sha256"] = content_hash(queue_ledger.plan)
                document["jobs"] = []  # Bindings are durably allocated by the Ledger.
            plan = self.state_dir / "plan.json"
            if accepted_index is not None:
                document["historical_accepted"] = accepted_index.descriptor
            if worker_runtime is not None:
                document["worker_runtime"] = worker_runtime.to_dict()
            if plan.exists():
                if read_json(plan) != document:
                    raise ValueError(
                        "controller plan is immutable; resume with the original config"
                    )
            else:
                write_json(plan, document)
            self._ledger = queue_ledger or Ledger(self.ledger_path, protocol)
            attempts = self._ledger.attempts()
            if queue_ledger is not None:
                self.jobs = tuple(
                    queue_ledger.job(a["binding"]) for a in attempts
                )
            for attempt in attempts:
                if attempt["state"] not in {"running", "fenced", "finalizing"}:
                    self._release_capacity(attempt["binding"], publication_complete=True)
            # A stopped controller may have reserved capacity before claiming.
            # Only remove promises absent from both durable authorities; never
            # infer an orphan from a missing GPU process or an unavailable queue.
            if getattr(self._ledger, "available", True):
                known = {attempt["binding"].sha256 for attempt in attempts}
                supervisor = next(iter(nodes.values()))
                known.update(
                    ExecutionOwner.from_dict(row["owner"]).binding_sha256
                    for row in self._node_snapshot()["executions"]
                )
                for binding in self.store.reserved_bindings():
                    if binding.sha256 not in known:
                        self._release_capacity(binding)
            self._setup_exchange()
            self._resume_local_supervision()
        except BaseException:
            self._supervision.close()
            self.publisher.close()
            self._io.shutdown(wait=False, cancel_futures=True)
            self._admission_io.shutdown(wait=False, cancel_futures=True)
            if self._ledger is not None:
                self._ledger.close()
                self._ledger = None
            os.close(self._lock_fd)
            self._lock_fd = None
            raise

    def _resume_local_supervision(self) -> None:
        snapshot = self._node_snapshot(active_only=True)
        current = {(d["uuid"], d.get("slot", 0)): d["current"] for d in snapshot["devices"]}
        for record in snapshot["executions"]:
            if not record["launch_requested"]:
                continue
            owner = ExecutionOwner.from_dict(record["owner"])
            job = next((j for j in self.jobs if j.binding.sha256 == owner.binding_sha256), None)
            if (job is not None and job.lane_key in self.nodes
                    and current.get((job.gpu_uuid, job.slot)) == owner.binding_sha256):
                receipt = record.get("receipt")
                if receipt is None or not CleanupReceipt.from_dict(receipt).verified:
                    self._supervision.watch(self.nodes[job.lane_key], job, owner)

    def close(self) -> None:
        with self._control_lock:
            if self._lock_fd is not None:
                # A launch already in flight may still register its owner. Drain
                # bounded local operations before closing their observer; never
                # release controller ownership with untracked launch side effects.
                local_io = [future for _, phase, future in self._inflight.values()
                            if phase not in {"observe", "admit", "admit_launch"}]
                local_io.extend(call["future"] for call in getattr(self, "_publication_calls", {}).values())
                local_io.extend(self._publication_preparations.values())
                local_io.extend(getattr(getattr(self, "queue_ledger", None), "_pending_calls", ()))
                if local_io and wait(local_io, timeout=60).not_done:
                    raise RuntimeError("local operations did not stop; controller ownership retained")
                self._supervision.close()
                for job, phase, future in self._inflight.values():
                    if phase == "admit":
                        future.add_done_callback(partial(self._discard_admission, job))
                workers_closed = False
                try:
                    self.publisher.close()
                    workers_closed = True
                finally:
                    self._io.shutdown(wait=False, cancel_futures=True)
                    self._admission_io.shutdown(wait=False, cancel_futures=True)
                    try:
                        if self._last_status is not None:
                            _final_status(
                                self, self._last_status, workers_closed=workers_closed
                            )
                    finally:
                        self._ledger.close()
                        self._ledger = None
                        os.close(self._lock_fd)
                        self._lock_fd = None

    def _setup_exchange(self) -> None:
        for path, mode in (
            (self.exchange_dir, 0o711),
            (self.exchange_dir / "requests", 0o755),
            (self.exchange_dir / "staging", 0o711),
            (self.exchange_dir / "runtime", 0o711),
        ):
            path.mkdir(mode=mode, parents=True, exist_ok=True)
            info = path.lstat()
            if (
                not stat.S_ISDIR(info.st_mode)
                or info.st_uid != os.geteuid()
                or info.st_mode & 0o022
            ):
                raise ValueError(
                    "exchange parents must be owned and not group/world writable"
                )
            # The service uses UMask=0077. Restore only the explicitly public
            # traversal/read bits here; private control and worker state stays private.
            path.chmod(mode)

    def workspace(self, job: Job) -> Path:
        return self.exchange_dir / "staging" / content_hash(job.binding.attempt_id)

    def _local_progress_path(self, job: Job) -> Path:
        return self.nodes[job.lane_key].root / "progress" / f"{job.binding.sha256}.json"

    def _request_progress_path(self, job: Job, document: dict) -> Path:
        # Requests are immutable. Old workers keep their original exchange path,
        # including after a controller restart with newer code.
        if "progress_path" not in document:
            return self.workspace(job) / "progress.json"
        path = self._local_progress_path(job)
        if document["progress_path"] != str(path):
            raise ValueError("worker request has another progress identity")
        return path

    def _request(self, job: Job, owner: ExecutionOwner) -> Recipe:
        request = self.exchange_dir / "requests" / f"{job.binding.sha256}.json"
        workspace = self.workspace(job)
        data = {
            "schema": "robotactile.worker-request.v1",
            "protocol": self.protocols[job.binding.key.protocol_sha256].document,
            "binding": asdict(job.binding),
            "owner_sha256": owner.sha256,
            "workspace": str(workspace),
            "factory": job.factory,
            "factory_sha256": job.factory_sha256,
        }
        if os.path.lexists(request):
            existing = read_json(request)
            progress_path = self._request_progress_path(job, existing)
            if "progress_path" in existing:
                data["progress_path"] = str(progress_path)
            if existing != data:
                raise ValueError(
                    "existing worker request has another execution identity"
                )
        else:
            if os.path.lexists(workspace):
                raise ValueError("refusing to adopt an unregistered worker workspace")
            # Both executors run on this node's filesystem. Only a same-UID
            # worker can traverse private node state; separated users retain
            # their existing workspace channel. No experiment fields change.
            if resolve_identity(job.user).uid == os.geteuid():
                progress_path = self._local_progress_path(job)
                _private(progress_path.parent)
                data["progress_path"] = str(progress_path)
            write_json(request, data)
        # Cross-user mode needs existing ancestor access; current-UID mode needs
        # no separate identity provisioning. Requests must not contain secrets.
        request.chmod(0o444)
        runtime = self.worker_runtime or PythonRuntime(python=job.binding.runner_path)
        if runtime.python != job.binding.runner_path:
            raise ValueError(
                "worker runtime must match the immutable binding.runner_path"
            )
        return runtime.recipe(
            "robotactile.worker",
            ("--request", str(request)),
            workspace=workspace,
            user=job.user,
            scratch=self.exchange_dir
            / "runtime"
            / content_hash(job.binding.attempt_id),
        )

    def _job(self, bound: ExecutionBinding) -> Job:
        for job in self.jobs:
            if job.binding == bound:
                return job
        if self.queue_ledger is not None:
            job = self.queue_ledger.job(bound)
            self.jobs = (*self.jobs, job)
            return job
        raise ValueError(
            "ledger contains an active attempt absent from the immutable plan"
        )

    def _select(self, ledger: Ledger, gpu_uuid: str, *, allow_new=True) -> tuple[Job | None, bool]:
        attempts = ledger.attempts()
        for attempt in attempts:
            if attempt["state"] in ("running", "fenced"):
                job = self._job(attempt["binding"])
                if job.lane_key == gpu_uuid:
                    return job, False
        if not self.nodes[gpu_uuid].pair_prepare_ready(_physical_uuid(gpu_uuid)):
            return None, False
        if self.queue_ledger is not None:
            if not allow_new:
                return None, False
            # Pending capacity admission is not a global claim. Avoid assigning
            # this node's other lanes the same candidate while reserve runs.
            excluded = sorted({
                job.binding.key.token
                for job, phase, _ in self._inflight.values()
                if phase in {"admit", "rpc_claim"} and job is not None
            })
            if self._remote_queue:
                if time.monotonic() < self._admission_rechecks.get(gpu_uuid, (0, 1))[0]:
                    return None, False
                batch = ledger.completion()
                states = batch.get("group_states")
                if states is not None and not (
                    states.get("pending", 0) or states.get("revoked", 0)
                    or batch.get("recovery_pending_groups", 0)
                ):
                    # No new eligible work in this fresh frame. Do not keep
                    # terminal/resource-stalled nodes alive with empty RPCs.
                    return None, False
                # Selection is read-only, not a claim. Serialize candidate reads
                # until their result joins the existing admission exclusions.
                if not any(phase == "rpc_select" for _, phase, _ in self._inflight.values()):
                    self._submit_rpc(gpu_uuid, None, "rpc_select", (
                        ("next_job", (_physical_uuid(gpu_uuid),), {"exclude_keys": tuple(excluded), "slot": _lane_slot(gpu_uuid)}),
                    ))
                return None, False
            job = self.queue_ledger.next_job(_physical_uuid(gpu_uuid), exclude_keys=excluded, slot=_lane_slot(gpu_uuid))
            return job, job is not None and all(
                a["id"] != job.binding.attempt_id for a in attempts
            )
        by_id = {a["id"] for a in attempts}
        latest = {a["binding"].key: a for a in attempts}
        for job in self.jobs:
            if job.lane_key != gpu_uuid or job.binding.attempt_id in by_id:
                continue
            previous = latest.get(job.binding.key)
            if previous and (
                previous["state"] != "retryable"
                or previous["retry_after"] > time.time()
            ):
                continue
            return job, True
        return None, False

    def _worker_progress(
        self, node: NodeSupervisor, job: Job, owner: ExecutionOwner, *, record: dict | None = None
    ) -> tuple[str, str] | None:
        path = self._worker_progress_paths.get(job.binding.sha256)
        if path is None:
            path = self.workspace(job) / "progress.json"
            try:
                started = read_json(self.workspace(job) / "started.json")
            except FileNotFoundError:
                # Do not cache before the worker acknowledges its channel.
                # Frozen older workers ignore the optional request field and
                # continue writing progress beside their durable artifacts.
                pass
            else:
                if (
                    started.get("binding_sha256") != job.binding.sha256
                    or started.get("owner_sha256") != owner.sha256
                ):
                    raise ValueError("foreign worker start acknowledgement")
                if "progress_path" in started:
                    request = (
                        self.exchange_dir / "requests" / f"{job.binding.sha256}.json"
                    )
                    document = read_json(request)
                    if (
                        document.get("schema") != "robotactile.worker-request.v1"
                        or document.get("binding") != asdict(job.binding)
                        or document.get("owner_sha256") != owner.sha256
                    ):
                        raise ValueError("foreign worker progress request")
                    path = self._request_progress_path(job, document)
                    if (
                        "progress_path" not in document
                        or started["progress_path"] != str(path)
                    ):
                        raise ValueError("worker progress acknowledgement mismatch")
                self._worker_progress_paths[job.binding.sha256] = path
        try:
            progress = read_json(path)
        except FileNotFoundError:
            return
        if (
            not isinstance(progress, dict)
            or progress.get("schema") != "robotactile.worker-progress.v1"
            or progress.get("binding_sha256") != job.binding.sha256
        ):
            raise ValueError("foreign worker progress")
        if (
            type(progress.get("sequence")) is not int or progress["sequence"] < 0
            or not isinstance(progress.get("condition"), str) or not progress["condition"]
            or not isinstance(progress.get("stage"), str) or not progress["stage"]
            or type(progress.get("observed_monotonic")) not in (int, float)
            or not math.isfinite(progress["observed_monotonic"])
            or progress["observed_monotonic"] < 0
            or (progress.get("resource_close_sequence") is not None and (
                type(progress["resource_close_sequence"]) is not int
                or not 0 <= progress["resource_close_sequence"] <= progress["sequence"]))
        ):
            raise ValueError("invalid worker progress fields")
        if record is None:
            record = node.execution(owner, job.binding)
        if record.get("owner") != asdict(owner) or record.get("binding") != asdict(job.binding):
            raise ValueError("progress snapshot differs from original owner/binding")
        health = record.get("_supervision_health")
        if health is not None:
            health["last_worker_sequence"] = progress["sequence"]
        if record["launch_closed"] or progress["sequence"] <= record["sequence"]:
            return
        observed = progress["observed_monotonic"]
        now = node.clock()
        if not 0 <= now - observed <= node.executor.limits.progress_s:
            return  # Stale files cannot refresh a hung worker's budget.
        node.progress(
            owner,
            progress["sequence"],
            progress["stage"],
            resource_close_sequence=progress.get("resource_close_sequence"),
        )
        if health is not None:
            health.update(consumed_sequence=progress["sequence"],
                          progress_deadline=now + node.executor.limits.progress_s)
        return progress["condition"], progress["stage"]

    def _commit(
        self, ledger: Ledger, job: Job, receipt, published: PublishedAttempt
    ) -> str:
        ledger.record_publication(
            job.binding,
            package_sha256=published.package_sha256,
            validator_sha256=published.validator_sha256,
            results=published.results,
            failure=published.failure,
        )
        return ledger.reconcile(
            job.binding,
            receipt,
            results=published.results,
            failure=published.failure,
            retry=self.retry,
        )

    def step_gpu(
        self, gpu_uuid: str, *, reconcile: bool = False, allow_new: bool = True
    ) -> dict:
        from robotactile.coordinator import QueueViewPending

        own_tick = self._remote_queue and not self.queue_ledger._in_tick
        if own_tick:
            self.queue_ledger.begin_tick()
        try:
            result = self._step_gpu(
                gpu_uuid, reconcile=reconcile,
                allow_new=allow_new and gpu_uuid not in getattr(self, "_disabled_lanes", set()),
            )
            return {**result, "gpu_uuid": _physical_uuid(gpu_uuid),
                    "slot": _lane_slot(gpu_uuid), "lane_key": gpu_uuid}
        except QueueViewPending:
            return {"state": "control_wait", "phase": "queue_view"}
        finally:
            if own_tick:
                self.queue_ledger.end_tick()

    def _step_gpu(
        self, gpu_uuid: str, *, reconcile: bool = False, allow_new: bool = True
    ) -> dict:
        """Advance one lane without waiting for OS work or artifact publication.

        Only this serialized control path writes Ledger. The bounded IO pool
        calls NodeSupervisor; the Publisher process only writes ArtifactStore.
        """
        with self._control_lock:
            ledger = self._ledger
            if ledger is None:
                raise RuntimeError("controller is closed")
            node = self.nodes[gpu_uuid]
            for binding in tuple(getattr(self, "_pending_releases", {}).values()):
                self._release_capacity(binding)
            # Consume dispatched acknowledgements even while the read frame is
            # dirty/offline. No new selection or owner is inferred from it.
            self._finish_publication_calls()
            inflight = self._inflight.get(gpu_uuid)
            if inflight is not None and inflight[1].startswith("rpc_"):
                return self._finish_rpc(gpu_uuid, node, allow_new)
            if self.queue_ledger is not None and not self.queue_ledger.connected():
                return self._offline_step(node, gpu_uuid)
            if self._remote_queue and self._uncertain_claims:
                attempts = {a["binding"].sha256: a for a in ledger.attempts()}
                for digest, uncertain in tuple(self._uncertain_claims.items()):
                    attempt = attempts.get(digest)
                    if attempt is None and self.nodes[uncertain.lane_key].snapshot(bindings=(digest,))["executions"]:
                        raise LeaseConflict("unconfirmed claim still has a physical owner")
                    if attempt is None or attempt["state"] not in {"running", "fenced", "finalizing"}:
                        self._release_capacity(uncertain.binding, publication_complete=attempt is not None)
                    elif uncertain not in self.jobs:
                        self.jobs = (*self.jobs, uncertain)
                    del self._uncertain_claims[digest]
            if reconcile:
                for attempt in ledger.attempts():
                    if (
                        attempt["state"] not in {"running", "fenced", "finalizing"}
                        and self._job(attempt["binding"]).lane_key == gpu_uuid
                    ):
                        self._release_capacity(attempt["binding"], publication_complete=True)
            published = self._publications(ledger, gpu_uuid)
            inflight = self._inflight.get(gpu_uuid)
            if inflight is not None:
                job, phase, future = inflight
                if not future.done():
                    return {
                        "state": "admitting"
                        if phase == "admit"
                        else "assigned"
                        if phase in {"prepare", "launch", "admit_launch"}
                        else "resource_wait"
                        if phase == "refresh"
                        else "running",
                        "phase": phase,
                        "attempt_id": job.binding.attempt_id if job else None,
                    }
                del self._inflight[gpu_uuid]
                try:
                    observed = future.result()
                except PairAdmissionWaiting:
                    if phase != "prepare":
                        raise
                    self._admission_backoff(gpu_uuid)
                    return {
                        "state": "pair_wait",
                        "attempt_id": job.binding.attempt_id,
                        "reason": "awaiting_peer_release",
                    }
                except (CapacityBlocked, BlockingIOError) as exc:
                    if phase not in {"admit", "admit_launch"}:
                        raise
                    self._admission_backoff(gpu_uuid)
                    self._storage_waiting.add(gpu_uuid)
                    return {
                        "state": "storage_blocked",
                        "attempt_id": job.binding.attempt_id,
                        "reason": "capacity_lock_busy" if isinstance(exc, BlockingIOError) else str(exc),
                    }
                if phase == "admit":
                    if not node.pair_prepare_ready(_physical_uuid(gpu_uuid)):
                        self._release_capacity(job.binding)
                        return {"state": "pair_wait", "reason": "awaiting_peer_release"}
                    if not allow_new:
                        self._release_capacity(job.binding)
                        return {"state": "drained"}
                    if self._remote_queue:
                        self._submit_rpc(gpu_uuid, job, "rpc_claim", (
                            ("claim", ({**job_dict(job), "binding": job.binding},), {}),
                            ("require_publication", (job.binding, self.store.validator_sha256), {}),
                        ))
                        return self._rpc_status(job, "rpc_claim")
                    try:
                        ledger.claim(job.binding)
                    except LeaseConflict:
                        if not any(
                            a["binding"] == job.binding for a in ledger.attempts()
                        ):
                            self._release_capacity(job.binding)
                        return {"state": "claim_conflict"}
                    if job not in self.jobs:
                        self.jobs = (*self.jobs, job)
                    self._admission_rechecks.pop(gpu_uuid, None)
                elif phase == "admit_launch":
                    if not allow_new:
                        return {
                            "state": "drained",
                            "attempt_id": job.binding.attempt_id,
                        }
                    owner = (self._bound_owners[job.binding.sha256] if self._remote_queue
                             else ledger.execution_owner(job.binding))
                    recipe = self._request(job, owner)
                    self._submit(
                        gpu_uuid, job, "launch", self._launch, node, job, owner, recipe
                    )
                    return {
                        "state": "assigned",
                        "phase": "launch",
                        "attempt_id": job.binding.attempt_id,
                    }
                if phase == "refresh":
                    if observed:
                        self._admission_rechecks.pop(gpu_uuid, None)
                    else:
                        self._admission_backoff(gpu_uuid)
                        return published or {
                            "state": "resource_wait",
                            "phase": "refresh",
                        }
                if phase == "prepare":
                    if observed is None:
                        self._revoke_unlaunched(
                            ledger, node, job, reason="device_admission_unavailable"
                        )
                        self._admission_backoff(gpu_uuid)
                        return {
                            "state": "admission_blocked",
                            "attempt_id": job.binding.attempt_id,
                        }
                    self._admission_rechecks.pop(gpu_uuid, None)
                    if self._remote_queue:
                        self._submit_bind(gpu_uuid, job, observed)
                        return self._rpc_status(job, "rpc_bind")
                    ledger.bind_execution(job.binding, observed)
                elif phase == "observe":
                    receipt, progress, fresh_probe = observed
                    if receipt is not None:
                        reported = self._cleanup_reported.get(receipt.owner.sha256)
                        if reported is not None and (
                            receipt == reported or receipt.observed_at < reported.observed_at
                        ):
                            receipt = None
                    if self._remote_queue:
                        calls = []
                        if progress is not None:
                            calls.append(("record_progress", (job.binding, *progress), {}))
                        if receipt is not None:
                            calls.append(self._cleanup_call(node, job, receipt))
                        if calls:
                            self._submit_rpc(gpu_uuid, job, "rpc_update", tuple(calls))
                            return self._rpc_status(job, "rpc_update")
                    if progress is not None:
                        with suppress(LeaseConflict):
                            ledger.record_progress(job.binding, *progress)
                    if receipt is not None:
                        self._record_cleanup(
                            ledger, node, job, receipt, fresh_probe=fresh_probe
                        )
                        return {
                            "state": "finalizing" if receipt.verified else "fenced",
                            "attempt_id": job.binding.attempt_id,
                        }
            if published is not None:
                return published
            return self._dispatch(ledger, node, gpu_uuid, allow_new)

    def _publications(self, ledger: Ledger, gpu_uuid: str) -> dict | None:
        """Drain ready receipts for this node before admitting more work.

        Completion is independent of which lane happens to be polled first.
        Verified cleanup transfers execution capacity to the bounded outbox.
        Its storage reservation is released only after terminal ledger commit.
        """
        while (outcome := self.publisher.poll()) is not None:
            self._publication_outcomes[outcome.binding_sha256] = outcome
            self._publication_recent_phase_seconds = [
                *getattr(self, "_publication_recent_phase_seconds", []),
                {
                    "binding_sha256": outcome.binding_sha256,
                    "phase_seconds": dict(outcome.phase_seconds),
                    "error_type": outcome.error_type,
                },
            ][-32:]
        finished = None
        pending = ledger.publication_jobs()
        pending_hashes = {p["binding"].sha256 for p in pending}
        self._prepare_publications(pending)
        acknowledged = (self._publication_outcomes.keys() - pending_hashes
                        - getattr(self, "_publication_calls", {}).keys())
        if acknowledged:
            # Only lost acknowledgements need history lookup. Ordinary polling
            # must not decode every completed attempt on every lane.
            for attempt in ledger.attempts():
                if attempt["binding"].sha256 in acknowledged:
                    if attempt["state"] in {"running", "fenced", "finalizing"}:
                        continue
                    self._release_publication(attempt["binding"])
        changed = False
        for item in pending:
            binding = item["binding"]
            job = self._job(binding)
            if binding.sha256 in getattr(self, "_publication_calls", {}):
                continue
            uncertain = getattr(self, "_publication_uncertain", {}).get(binding.sha256)
            if uncertain is not None:
                kind, call, prior_count = uncertain
                kwargs = call[2]
                if kind == "error":
                    committed = (
                        item["error"] == call[1][1]
                        and item["retry_after"] == kwargs["retry_after"]
                        and item.get("failure_count", 0) == prior_count + int(kwargs["count_failure"])
                        and item["status"] == ("blocked" if kwargs["retry_after"] is None else "retry_wait")
                    )
                    if committed:
                        self._publication_outcomes.pop(binding.sha256, None)
                        del self._publication_uncertain[binding.sha256]
                        continue
                    if item.get("failure_count", 0) != prior_count:
                        raise LeaseConflict("publication error acknowledgement is ambiguous")
                elif item["status"] != "retry_wait":
                    del self._publication_uncertain[binding.sha256]
                    continue
                # Retry the *same* infrastructure write only after a fresh view
                # proves its failure counter was not incremented. No new rollout.
                self._start_publication_calls(binding, kind, (call,), prior_count)
                continue
            outcome = self._publication_outcomes.get(binding.sha256)
            if outcome is None:
                continue
            if outcome.error is not None:
                # Publication recovery never creates a scientific attempt.
                capacity = outcome.error_type == "CapacityBlocked"
                transient = outcome.error_type in {
                    "TimeoutError", "ConnectionError", "BlockingIOError",
                    "InterruptedError", "PublisherExited",
                } or outcome.error_errno in {errno.EAGAIN, errno.EINTR, errno.ESTALE}
                retry_after = (
                    time.time() + 30 if capacity
                    else time.time() + 1 if transient and item.get("failure_count", 0) < 1
                    else None
                )
                kwargs = {"retry_after": retry_after, "count_failure": not capacity}
                if self._remote_queue:
                    self._start_publication_calls(binding, "error", (
                        ("publication_error", (binding, outcome.error), kwargs),
                    ), item.get("failure_count", 0))
                    continue
                ledger.publication_error(binding, outcome.error, **kwargs)
                changed = True
                del self._publication_outcomes[binding.sha256]
                continue
            if self._remote_queue:
                published = outcome.published
                self._start_publication_calls(binding, "commit", (
                    ("record_publication", (binding,), {
                        "package_sha256": published.package_sha256,
                        "validator_sha256": published.validator_sha256,
                        "results": published.results, "failure": published.failure,
                    }),
                    ("reconcile", (binding, item["receipt"]), {
                        "results": published.results, "failure": published.failure,
                        "retry": self.retry,
                    }),
                ))
                continue
            state = self._commit(ledger, job, item["receipt"], outcome.published)
            changed = True
            self._release_publication(binding)
            if job.lane_key == gpu_uuid:
                finished = {
                    "state": state,
                    "attempt_id": binding.attempt_id,
                    "package_sha256": outcome.published.package_sha256,
                    "failure": asdict(outcome.published.failure)
                    if outcome.published.failure
                    else None,
                }
        # The bounded publisher drains the durable outbox; only this controller
        # commits receipts to Ledger. Restart recovers the same package/binding.
        if not self.publisher.available_slots:
            return finished
        for item in ledger.publication_jobs() if changed else pending:
            if not self.publisher.available_slots:
                break
            if item["binding"].sha256 in self._publication_outcomes:
                continue
            if item["binding"].sha256 in getattr(self, "_publication_calls", {}):
                continue
            status = item["status"]
            if status == "retry_wait" and item["retry_after"] <= time.time():
                if self._remote_queue:
                    self._start_publication_calls(item["binding"], "retry", (
                        ("publication_retry", (item["binding"],), {}),
                    ))
                    continue
                ledger.publication_retry(item["binding"])
                status = "queued"
            if status in {"queued", "published"}:
                if item["binding"].sha256 not in self._publication_ready:
                    continue
                self.publisher.start(
                    PublishSpec(
                        self.protocols[item["binding"].key.protocol_sha256],
                        item["binding"],
                        item["source"],
                        item["receipt"],
                    )
                )
        return finished

    def _prepare_publications(self, pending) -> None:
        """One idempotent execution -> outbox path, including after restart.

        Metadata work uses the existing admission executor, never a lane's RPC
        thread. Promotion does not wait for a Publisher process or central ACK.
        A full outbox retains the original reservation and applies backpressure.
        """
        hashes = {item["binding"].sha256 for item in pending}
        self._publication_ready.intersection_update(hashes)
        for digest, future in tuple(self._publication_preparations.items()):
            if not future.done():
                continue
            del self._publication_preparations[digest]
            try:
                promoted = future.result()
            except (CapacityBlocked, BlockingIOError) as exc:
                self._publication_buffer_waiting[digest] = {
                    "reason": str(exc), "retry_at": time.monotonic() + 2,
                }
                continue
            except Exception as exc:
                if digest in hashes:
                    self._publication_buffer_waiting[digest] = {
                        "reason": str(exc), "retry_at": float("inf"),
                    }
                    self._publication_outcomes[digest] = PublishOutcome(
                        digest, error=str(exc), error_type=type(exc).__name__,
                        error_errno=getattr(exc, "errno", None),
                    )
                continue
            self._publication_buffer_waiting.pop(digest, None)
            if digest in hashes:
                self._publication_ready.add(digest)
            if promoted:
                self._wake_storage_waiters()
        self._publication_buffer_waiting = {
            key: value for key, value in self._publication_buffer_waiting.items()
            if key in hashes
        }
        for item in pending:
            binding = item["binding"]
            digest = binding.sha256
            if (digest in self._publication_ready
                    or digest in self._publication_preparations
                    or digest in self._publication_outcomes
                    or digest in self._publication_calls):
                continue
            waiting = self._publication_buffer_waiting.get(digest)
            if waiting and time.monotonic() < waiting["retry_at"]:
                continue
            self._publication_preparations[digest] = self._admission_io.submit(
                self.store.finish_execution, binding, item["receipt"], blocking=False,
            )

    def _start_publication_calls(self, binding, kind, calls, prior_count=0):
        self._publication_calls[binding.sha256] = {
            "binding": binding, "kind": kind, "calls": calls, "prior_count": prior_count,
            "future": self.queue_ledger.start_calls(self._io, calls),
        }

    def _finish_publication_calls(self):
        for digest, operation in tuple(getattr(self, "_publication_calls", {}).items()):
            future = operation["future"]
            if not future.done():
                continue
            del self._publication_calls[digest]
            kind = operation["kind"]
            try:
                self.queue_ledger.finish_calls(future)
            except ConnectionError:
                if kind != "commit":
                    self._publication_uncertain[digest] = (
                        kind, operation["calls"][0], operation["prior_count"],
                    )
                raise
            self._publication_uncertain.pop(digest, None)
            if kind == "commit":
                self._release_publication(operation["binding"])
            elif kind == "error":
                self._publication_outcomes.pop(digest, None)

    @property
    def _remote_queue(self) -> bool:
        return isinstance(getattr(getattr(self, "queue_ledger", None), "target", None), str)

    @staticmethod
    def _rpc_status(job, phase):
        return {"state": "control_wait", "phase": phase,
                "attempt_id": job.binding.attempt_id if job else None}

    def _submit_rpc(self, gpu_uuid, job, phase, calls):
        self._inflight[gpu_uuid] = (
            job, phase, self.queue_ledger.start_calls(self._io, calls),
        )
        if phase == "rpc_update":
            for method, args, _kwargs in calls:
                if method in {"reconcile", "queue_publication"}:
                    self._pending_cleanup_reports[gpu_uuid] = args[1]

    def _submit_bind(self, gpu_uuid, job, owner):
        self._submit_rpc(gpu_uuid, job, "rpc_bind", (
            ("require_publication", (job.binding, self.store.validator_sha256), {}),
            ("bind_execution", (job.binding, owner), {}),
        ))

    def _finish_rpc(self, gpu_uuid, node, allow_new):
        job, phase, future = self._inflight[gpu_uuid]
        if not future.done():
            return self._rpc_status(job, phase)
        del self._inflight[gpu_uuid]
        cleanup = self._pending_cleanup_reports.pop(gpu_uuid, None)
        try:
            results = self.queue_ledger.finish_calls(future)
        except ConnectionError:
            if phase in {"rpc_claim", "rpc_revoke"}:
                self._uncertain_claims[job.binding.sha256] = job
            raise
        except LeaseConflict as exc:
            if phase == "rpc_update" and cleanup is not None and str(exc) == "stale cleanup observation":
                # Central authority already has a newer receipt for this owner.
                # Do not replay this cached observation or release anything;
                # only a later Supervisor observation may advance cleanup.
                self._remember_cleanup_report(cleanup)
                return {"state": "cleanup_wait", "reason": "stale_cleanup_observation",
                        "attempt_id": job.binding.attempt_id}
            if phase not in {"rpc_claim", "rpc_revoke"}:
                raise
            if phase == "rpc_claim":
                self._uncertain_claims[job.binding.sha256] = job
            # The next fresh frame determines whether the claim was committed.
            # Never release an uncertain reservation on a transport/conflict path.
            return {"state": "claim_conflict", "attempt_id": job.binding.attempt_id}
        if cleanup is not None:
            self._remember_cleanup_report(cleanup)
        if phase == "rpc_select":
            row = results[0]
            if not node.pair_prepare_ready(_physical_uuid(gpu_uuid)):
                return {"state": "pair_wait", "reason": "awaiting_peer_release"}
            allow_new = allow_new and node.admission(_physical_uuid(gpu_uuid))["allow_new"]
            if row is None or not allow_new:
                return {"state": "no_claimable_job" if allow_new else "drained"}
            if time.monotonic() < self._admission_rechecks.get(gpu_uuid, (0, 1))[0]:
                return {"state": "storage_blocked", "reason": "admission_backoff"}
            job = Job(**row)
            if job.lane_key != gpu_uuid or job.binding.host != self.queue_ledger.node_id:
                raise LeaseConflict("candidate belongs to another lane or node")
            self._submit_admission(gpu_uuid, job, "admit")
            return {"state": "admitting", "phase": "admit", "attempt_id": job.binding.attempt_id}
        if phase == "rpc_claim":
            self._claimed_ready.add(job.binding.sha256)
            if job not in self.jobs:
                self.jobs = (*self.jobs, job)
            self._admission_rechecks.pop(gpu_uuid, None)
        elif phase == "rpc_bind":
            # Node ownership is immutable for this complete binding; the remote
            # bind acknowledgement is required before launch admission.
            record = next(r for r in node.snapshot(bindings=(job.binding.sha256,))["executions"]
                          if r["owner"]["binding_sha256"] == job.binding.sha256)
            self._bound_owners[job.binding.sha256] = ExecutionOwner.from_dict(record["owner"])
        elif phase == "rpc_revoke":
            self._release_capacity(job.binding)
        return self._rpc_status(job, "queue_view")

    def _release_capacity(self, binding, *, publication_complete: bool = False) -> bool:
        """No flock wait on the control thread; retain only acknowledged releases."""
        if not hasattr(self, "_pending_releases"):
            self._pending_releases = {}
        if not hasattr(self, "_terminal_capacity_releases"):
            self._terminal_capacity_releases = set()
        if publication_complete:
            self._terminal_capacity_releases.add(binding.sha256)
        try:
            if binding.sha256 in self._terminal_capacity_releases:
                self.store.release(binding, blocking=False, publication_complete=True)
            else:
                self.store.release(binding, blocking=False)
        except BlockingIOError:
            self._pending_releases[binding.sha256] = binding
            return False
        self._pending_releases.pop(binding.sha256, None)
        self._terminal_capacity_releases.discard(binding.sha256)
        self._wake_storage_waiters()
        return True

    def _release_publication(self, binding: ExecutionBinding) -> None:
        # Call only after central acknowledgement; keep the outcome if release
        # fails so the next poll can finish the same reservation idempotently.
        if self._release_capacity(binding, publication_complete=True):
            del self._publication_outcomes[binding.sha256]

    def _wake_storage_waiters(self) -> None:
        # Only capacity waiters are woken; resource quarantine and cleanup
        # backoff remain under their existing Supervisor authority.
        for uuid in getattr(self, "_storage_waiting", ()):
            self._admission_rechecks.pop(uuid, None)
        self._storage_waiting = set()

    def _dispatch(
        self, ledger: Ledger, node: NodeSupervisor, gpu_uuid: str, allow_new: bool
    ) -> dict:
        admission = node.admission(_physical_uuid(gpu_uuid))
        passive_cleanup = False
        records = None
        if (
            _physical_uuid(gpu_uuid) in admission["recheck_gpu_uuids"]
            or _physical_uuid(gpu_uuid) in admission.get("reserved_gpu_uuids", [])
        ):
            snapshot = node.snapshot(active_only=True)
            records = snapshot["executions"]
            device = next(d for d in snapshot["devices"] if d["uuid"] == _physical_uuid(gpu_uuid))
            record = next(
                (
                    r
                    for r in records
                    if r["owner"]["binding_sha256"] == device["current"]
                ),
                None,
            )
            receipt = (
                CleanupReceipt.from_dict(record["receipt"])
                if record and record["receipt"] else None
            )
            passive_cleanup = bool(receipt and receipt.lifecycle_verified)
            current_attempt = bool(record) and any(
                attempt["state"] in {"running", "fenced", "finalizing"}
                and attempt["binding"].sha256 == record["owner"]["binding_sha256"]
                for attempt in ledger.attempts()
            )
            # Current attempts keep their original cleanup reconciliation/backoff.
            # A reaped owner from an older campaign needs only passive GPU facts.
            # Historical verified receipts remain immutable.
            if record is None or (
                receipt and receipt.verified
            ) or not current_attempt:
                if not node.pair_prepare_ready(_physical_uuid(gpu_uuid)):
                    return {"state": "pair_wait", "reason": "awaiting_peer_release"}
                # Claims without a physical owner can move; an original owner
                # always stays with its Supervisor until cleanup is verified.
                for attempt in ledger.attempts():
                    if attempt["state"] == "running":
                        job = self._job(attempt["binding"])
                        if job.lane_key == gpu_uuid:
                            self._revoke_unlaunched(
                                ledger, node, job, reason="device_quarantined"
                            )
                            if self._remote_queue and gpu_uuid in self._inflight:
                                return self._rpc_status(job, "rpc_revoke")
                retry_at, _ = self._admission_rechecks.get(gpu_uuid, (0.0, 1.0))
                if time.monotonic() < retry_at:
                    return {
                        "state": "resource_blocked"
                        if _physical_uuid(gpu_uuid) in admission["recovery_exhausted_gpu_uuids"]
                        else "resource_wait",
                        "phase": "refresh",
                        "reason": "resource_recovery_budget_exhausted"
                        if _physical_uuid(gpu_uuid) in admission["recovery_exhausted_gpu_uuids"]
                        else "awaiting_device_resource_cleanup",
                    }
                self._submit(gpu_uuid, None, "refresh", node.reconcile_device, _physical_uuid(gpu_uuid))
                return {"state": "resource_wait", "phase": "refresh"}
        if _physical_uuid(gpu_uuid) in admission["recovery_exhausted_gpu_uuids"] and not passive_cleanup:
            return {
                "state": "resource_blocked",
                "reason": "resource_recovery_budget_exhausted",
            }
        allow_new = allow_new and admission["allow_new"]
        job, new = self._select(ledger, gpu_uuid, allow_new=allow_new)
        if job is None:
            if allow_new and time.monotonic() < self._admission_rechecks.get(gpu_uuid, (0, 1))[0]:
                return {"state": "storage_blocked", "reason": "admission_backoff"}
            if self._remote_queue and any(
                phase == "rpc_select" for _, phase, _ in self._inflight.values()
            ):
                return self._rpc_status(None, "rpc_select")
            if any(
                self._job(p["binding"]).lane_key == gpu_uuid
                and p["status"] != "blocked"
                for p in ledger.publication_jobs()
            ):
                return {"state": "finalizing"}
            return {"state": "no_claimable_job" if allow_new else "drained"}
        if not allow_new and new:
            return {"state": "drained"}
        if new:
            retry_at, _ = self._admission_rechecks.get(gpu_uuid, (0.0, 1.0))
            if time.monotonic() < retry_at:
                return {"state": "storage_blocked", "reason": "admission_backoff"}
            self._submit_admission(gpu_uuid, job, "admit")
            return {
                "state": "admitting",
                "phase": "admit",
                "attempt_id": job.binding.attempt_id,
            }
        if not self._remote_queue:
            ledger.require_publication(job.binding, self.store.validator_sha256)
        records = records if records is not None else node.snapshot(
            bindings=(job.binding.sha256,)
        )["executions"]
        record = next(
            (r for r in records if r["owner"]["binding_sha256"] == job.binding.sha256),
            None,
        )
        if record is None:
            if not node.pair_prepare_ready(_physical_uuid(gpu_uuid)):
                return {
                    "state": "pair_wait",
                    "attempt_id": job.binding.attempt_id,
                    "reason": "awaiting_peer_release",
                }
            if not allow_new:
                return {"state": "drained", "attempt_id": job.binding.attempt_id}
            retry_at, _ = self._admission_rechecks.get(gpu_uuid, (0.0, 1.0))
            if time.monotonic() < retry_at:
                return {
                    "state": "admission_blocked",
                    "attempt_id": job.binding.attempt_id,
                }
            if self._remote_queue and job.binding.sha256 not in self._claimed_ready:
                # Repair a lost claim/require acknowledgement before prepare.
                self._submit_rpc(gpu_uuid, job, "rpc_claim", (
                    ("claim", ({**job_dict(job), "binding": job.binding},), {}),
                    ("require_publication", (job.binding, self.store.validator_sha256), {}),
                ))
                return self._rpc_status(job, "rpc_claim")
            self._submit(gpu_uuid, job, "prepare", self._prepare, node, job, gpu_uuid)
            return {
                "state": "assigned",
                "phase": "prepare",
                "attempt_id": job.binding.attempt_id,
            }
        owner = ExecutionOwner.from_dict(record["owner"])
        if self._remote_queue:
            if self._bound_owners.get(job.binding.sha256) != owner:
                self._submit_bind(gpu_uuid, job, owner)
                return self._rpc_status(job, "rpc_bind")
        else:
            ledger.bind_execution(job.binding, owner)
        if not record["launch_requested"] and not record["launch_closed"]:
            if not allow_new:
                # Preserve any prepared owner for a later explicit resume;
                # fatal control errors must not start additional workers.
                return {"state": "drained", "attempt_id": job.binding.attempt_id}
            retry_at, _ = self._admission_rechecks.get(gpu_uuid, (0.0, 1.0))
            if time.monotonic() < retry_at:
                return {
                    "state": "storage_blocked",
                    "reason": "admission_backoff",
                    "attempt_id": job.binding.attempt_id,
                }
            self._submit_admission(gpu_uuid, job, "admit_launch")
        else:
            self._submit(
                gpu_uuid, job, "observe", self._observe, node, job, owner, record
            )
        return {
            "state": "assigned"
            if self._inflight[gpu_uuid][1] in {"launch", "admit_launch"}
            else "running",
            "phase": self._inflight[gpu_uuid][1],
            "attempt_id": job.binding.attempt_id,
        }

    def _revoke_unlaunched(self, ledger, node, job: Job, *, reason: str) -> bool:
        """Release an unstarted shared claim, never a prepared physical owner.

        Called only after its IO future completes, under the controller lock.
        Local Supervisor evidence and the coordinator's atomic owner check both
        have to agree; loss of acknowledgement is not permission to migrate.
        """
        if self.queue_ledger is None:
            return False
        if any(
            record["owner"]["binding_sha256"] == job.binding.sha256
            for record in node.snapshot()["executions"]
        ):
            return False
        try:
            if self._remote_queue:
                self._submit_rpc(job.lane_key, job, "rpc_revoke", (
                    ("revoke_unlaunched", (job.binding,), {"reason": reason}),
                ))
                return False
            ledger.revoke_unlaunched(job.binding, reason=reason)
        except LeaseConflict:
            # The authoritative atomic check found execution/publication
            # evidence; that owner must finish through its original lifecycle.
            return False
        self._release_capacity(job.binding)
        return True

    def _submit(self, gpu_uuid, job, phase, function, *args) -> None:
        if phase == "observe":
            node, original_job, owner, _record = args
            future = self._supervision.sample(node, original_job, owner)
        else:
            future = self._io.submit(function, *args)
        self._inflight[gpu_uuid] = (job, phase, future)

    def _submit_admission(self, gpu_uuid: str, job: Job, phase: str) -> None:
        self._inflight[gpu_uuid] = (
            job,
            phase,
            self._admission_io.submit(
                self.store.reserve, job.binding, self.exchange_dir / "staging",
                blocking=False, execution_limit=len(self.nodes),
            ),
        )

    def _discard_admission(self, job: Job, future: Future) -> None:
        """A stopped controller never leaves an unclaimed storage promise."""
        if future.cancelled():
            return
        try:
            self.store.release(job.binding, blocking=False)
        except Exception:
            _LOG.exception(
                "Could not release unclaimed admission %s", job.binding.sha256
            )

    def _offline_step(self, node, gpu_uuid):
        """No new claims during disconnection; finish existing physical owners.

        Reports/receipts stay in NodeSupervisor. Reconnection replays the same
        bindings into the Ledger, not another worker or an extended runtime.
        """
        inflight = self._inflight.get(gpu_uuid)
        if inflight is not None:
            if not inflight[2].done():
                return {"state": "coordinator_unavailable", "phase": inflight[1]}
            job, phase, future = inflight
            try:
                try:
                    future.result()
                except (CapacityBlocked, BlockingIOError):
                    if phase not in {"admit", "admit_launch"}:
                        raise
            finally:
                if phase == "admit":
                    self._release_capacity(job.binding)
                del self._inflight[gpu_uuid]
        snapshot = node.snapshot(active_only=True)
        current = {d["uuid"]: d["current"] for d in snapshot["devices"]}
        for record in snapshot["executions"]:
            if (
                record["owner"]["gpu_uuid"] != _physical_uuid(gpu_uuid)
                or not record["launch_requested"]
                or current.get(_physical_uuid(gpu_uuid)) != record["owner"]["binding_sha256"]
            ):
                continue
            if (
                record["receipt"]
                and CleanupReceipt.from_dict(record["receipt"]).verified
            ):
                continue
            job = next(
                (
                    j
                    for j in self.jobs
                    if j.binding.sha256 == record["owner"]["binding_sha256"]
                ),
                None,
            )
            if job is not None:
                owner = ExecutionOwner.from_dict(record["owner"])
                self._submit(
                    gpu_uuid, job, "observe", self._observe, node, job, owner, record
                )
                break
        return {"state": "coordinator_unavailable", "new_claims_paused": True}

    def _admission_backoff(self, gpu_uuid: str) -> None:
        _, delay = self._admission_rechecks.get(gpu_uuid, (0.0, 1.0))
        self._admission_rechecks[gpu_uuid] = (
            time.monotonic() + delay,
            min(delay * 2, 30.0),
        )

    @staticmethod
    def _prepare(node, job, gpu_uuid):
        try:
            device = next(
                (d for d in node.snapshot(active_only=True)["devices"] if d["uuid"] == _physical_uuid(gpu_uuid)), None
            )
            # Same Supervisor authority and strict health predicate. An
            # unresolved prior owner cannot be replaced by this refresh.
            if (
                device
                and device["admission"] == "quarantined"
                and not node.refresh_device(_physical_uuid(gpu_uuid))
            ):
                return None
            return node.prepare(job.binding, job.gpu_uuid)
        except PairAdmissionWaiting:
            raise
        except AdmissionBlocked as exc:
            if str(exc) == "GPU operation already in progress":
                raise
            return None

    def _launch(self, node, job, owner, recipe):
        # Gate denial has no launch side effect. Persisted launch intent in the
        # Supervisor prevents duplicate starts after an uncertain acknowledgement.
        try:
            node.launch(owner, recipe)
        except AdmissionBlocked:
            return
        self._supervision.watch(node, job, owner)

    def _observe(
        self,
        node: NodeSupervisor,
        job: Job,
        owner: ExecutionOwner,
        record: dict,
    ) -> tuple[CleanupReceipt | None, tuple[str, str] | None, bool]:
        progress = None
        if not record["launch_closed"]:
            try:
                # The local consumer just checked this owner/binding snapshot.
                # NodeSupervisor.progress rechecks durable identity and deadlines
                # under its lock; another whole-node read adds no authority.
                progress = self._worker_progress(node, job, owner, record=record)
            except ValueError as exc:
                if "_supervision_health" in record:
                    record["_supervision_health"]["observation_error"] = type(exc).__name__
                node.begin_cleanup(owner, reason=f"worker_progress_invalid: {exc}")
            except Exception as exc:
                # A temporary read or lock failure is not scientific evidence.
                # Keep original budgets and let the independent tick enforce them.
                if "_supervision_health" in record:
                    record["_supervision_health"]["observation_error"] = type(exc).__name__
        previous_receipt = record.get("receipt")
        unverified = (
            previous_receipt is not None
            and not CleanupReceipt.from_dict(previous_receipt).verified
        )
        now = time.monotonic()
        next_check, _ = self._cleanup_rechecks.get(owner.sha256, (0.0, 1.0))
        recheck = unverified and now >= next_check
        receipt = node.tick(owner, recheck=recheck)
        # Probe backoff belongs to the local consumer, not delayed Ledger IO.
        if receipt is not None and not receipt.verified and (not unverified or recheck):
            _, delay = self._cleanup_rechecks.get(owner.sha256, (0.0, 1.0))
            self._cleanup_rechecks[owner.sha256] = (time.monotonic() + delay, min(delay * 2, 30.0))
        elif receipt is not None and receipt.verified:
            self._cleanup_rechecks.pop(owner.sha256, None)
        return receipt, progress, not unverified or recheck

    def _record_cleanup(self, ledger, node, job, receipt, *, fresh_probe=True) -> None:
        method, args, kwargs = self._cleanup_call(node, job, receipt)
        getattr(ledger, method)(*args, **kwargs)
        self._remember_cleanup_report(receipt)

    def _remember_cleanup_report(self, receipt: CleanupReceipt) -> None:
        key = receipt.owner.sha256
        previous = self._cleanup_reported.get(key)
        if previous is None or receipt.observed_at >= previous.observed_at:
            self._cleanup_reported[key] = receipt

    def _cleanup_call(self, node, job, receipt):
        if not receipt.verified:
            return "reconcile", (job.binding, receipt), {}
        source = self.workspace(job)
        record = next(
            r
            for r in node.snapshot(bindings=(job.binding.sha256,))["executions"]
            if r["owner"] == asdict(receipt.owner)
        )
        never_launched = (
            receipt.owner.binding_sha256 == job.binding.sha256
            and record.get("binding") == asdict(job.binding)
            and job.binding.output_uri == str(source / "output")
            and record.get("launch_requested") is False
            and record.get("launch_closed") is True
            and record.get("stage") == "prepared"
            and type(record.get("sequence")) is int
            and record["sequence"] == -1
        )
        # A closed prepare intent may never have created a worker workspace.
        # lexists preserves even dangling symlinks for publication validation.
        if (
            record.get("retired_boot") == node.boot_id or never_launched
        ) and not os.path.lexists(source):
            source = None
        return "queue_publication", (job.binding, receipt, source), {}

    def _attempt_status(self, ledger: Ledger, node: dict) -> list[dict]:
        """Project existing authorities; never inspect workers or revalidate packages."""
        planned = {job.binding.sha256: job for job in self.jobs}
        executions = {
            record["owner"]["binding_sha256"]: record for record in node["executions"]
        }
        publications = {
            item["binding"].sha256: item["status"] for item in ledger.publication_jobs()
        }
        status = []
        for attempt in ledger.attempts():
            binding = attempt["binding"]
            job = planned.get(binding.sha256)
            if job is None:
                continue
            record = executions.get(binding.sha256, {})
            receipt = record.get("receipt")
            status.append(
                {
                    "attempt_id": attempt["id"],
                    "binding_sha256": binding.sha256,
                    "model": binding.key.model,
                    "task": binding.key.task,
                    "seed": binding.key.seed,
                    "gpu_uuid": job.gpu_uuid,
                    "slot": job.slot,
                    "lane_key": job.lane_key,
                    "state": attempt["state"],
                    "publication_status": publications.get(binding.sha256),
                    "protocol_sha256": binding.key.protocol_sha256,
                    "execution_state": (
                        "running"
                        if (record.get("unit_state") or {}).get("active")
                        else "launching"
                        if record.get("launch_requested")
                        and not record.get("launch_closed")
                        else "assigned"
                        if attempt["state"] == "running"
                        else attempt["state"]
                    ),
                    "failure": attempt["failure"],
                    "last_stage": record.get("stage"),
                    "unit_state": record.get("unit_state"),
                    "unit_observed_at_unix": record.get("unit_observed_at_unix"),
                    "supervisor_reason": record.get("reason"),
                    "cleanup_verified": CleanupReceipt.from_dict(receipt).verified
                    if receipt
                    else None,
                    "cleanup": self._cleanup_status(record, node),
                }
            )
        return status

    def _cleanup_status(self, record: dict, node: dict) -> dict | None:
        """Explain the existing receipt and recovery budget; never probe or release."""
        raw = record.get("receipt")
        if raw is None:
            return None
        receipt = CleanupReceipt.from_dict(raw)
        blockers = [
            name
            for name in (
                "launch_closed",
                "unit_stopped",
                "descendants_empty",
                "slot_released" if raw.get("scope") == "execution_slot_v1" else "gpu_clients_absent",
            )
            if getattr(receipt, name) is not True
        ]
        if receipt.probe_error:
            blockers.append("probe_error")
        device = next(
            (d for d in node["devices"]
             if d["uuid"] == receipt.owner.gpu_uuid
             and d.get("slot", 0) == next(
                 (job.slot for job in self.jobs
                  if job.binding.sha256 == receipt.owner.binding_sha256), 0)), {}
        )
        observation = device.get("observation") or {}
        if (
            observation.get("binding_sha256") != receipt.owner.binding_sha256
            or observation.get("generation") != receipt.owner.generation
            or observation.get("boot_id") != receipt.owner.boot_id
        ):
            observation = {}
        exhausted = (
            not receipt.verified
            and device.get("current") == receipt.owner.binding_sha256
            and receipt.owner.gpu_uuid
            in node["admission"]["recovery_exhausted_gpu_uuids"]
        )
        retry_at, _ = self._cleanup_rechecks.get(receipt.owner.sha256, (0.0, 1.0))
        return {
            "observed_at_unix": receipt.observed_at,
            "blockers": blockers,
            "gpu_clients_absent": receipt.gpu_clients_absent,
            "cleanup_scope": raw.get("scope", "physical_gpu"),
            "slot_released": getattr(receipt, "slot_released", None),
            "gpu_healthy": receipt.gpu_healthy,
            "probe_error": receipt.probe_error,
            "recovery_deadline_unix": observation.get("recovery_deadline_unix"),
            "recovery_exhausted": exhausted,
            "probe_sequence": observation.get("probe_sequence"),
            "next_recheck_at_unix": time.time() + max(0, retry_at - time.monotonic())
            if not receipt.verified and not exhausted
            else None,
        }

    def _completion(self, ledger: Ledger, node: dict) -> dict:
        """Project the finite plan from existing authorities, never GPU idleness."""
        if self.queue_ledger is not None:
            batch = self.queue_ledger.completion()
            local = {job.binding.sha256: job.binding.attempt_id for job in self.jobs}
            unresolved = set(batch["unresolved_attempts"])
            for record in node["executions"]:
                binding = record["owner"]["binding_sha256"]
                if binding in local and (
                    not record["launch_closed"]
                    or not record["receipt"]
                    or not CleanupReceipt.from_dict(record["receipt"]).verified
                ):
                    unresolved.add(local[binding])
            for device in node["devices"]:
                if device["current"] in local and device["admission"] in {
                    "quarantined",
                    "boot_recheck",
                }:
                    unresolved.add(local[device["current"]])
            return {
                **batch,
                "terminal": batch["terminal"] and not unresolved,
                "successful": batch["successful"] and not unresolved,
                "unresolved_attempts": sorted(unresolved),
            }
        groups = {job.binding.key for job in self.jobs}
        attempts = [a for a in ledger.attempts() if a["binding"].key in groups]
        latest = {a["binding"].key: a for a in attempts}
        publications = {p["binding"].attempt_id: p for p in ledger.publication_jobs()}
        used = {a["id"] for a in attempts}
        remaining = {
            job.binding.key for job in self.jobs if job.binding.attempt_id not in used
        }
        missing = set(ledger.missing())
        counts: dict[str, int] = {}
        for key in groups:
            previous = latest.get(key)
            state = (
                "accepted"
                if key not in missing
                else previous["state"]
                if previous
                else "pending"
            )
            state = completion_state(
                state,
                publication_status=publications.get(previous["id"], {}).get("status")
                if previous
                else None,
                retry_pending=key in remaining,
            )
            counts[state] = counts.get(state, 0) + 1

        unresolved = {
            a["id"]
            for a in attempts
            if a["state"] in {"running", "fenced"}
            or (
                a["state"] == "finalizing"
                and publications[a["id"]]["status"] != "blocked"
            )
        }
        planned = {job.binding.sha256: job.binding.attempt_id for job in self.jobs}
        for record in node["executions"]:
            attempt = planned.get(record["owner"]["binding_sha256"])
            if attempt is not None and (
                not record["launch_closed"]
                or record["receipt"] is None
                or not CleanupReceipt.from_dict(record["receipt"]).verified
            ):
                unresolved.add(attempt)
        # A later explicit health refresh may clear quarantine without rewriting
        # the historical receipt. Do not fence unrelated/newer device owners.
        for device in node["devices"]:
            if (
                device["admission"] in {"quarantined", "boot_recheck"}
                and device["current"] in planned
            ):
                unresolved.add(planned[device["current"]])
        terminal = not unresolved and set(counts) <= {
            "accepted",
            "blocked",
            "exhausted",
            "publication_blocked",
        }
        return {
            "terminal": terminal,
            "successful": terminal and counts.get("accepted", 0) == len(groups),
            "planned_groups": len(groups),
            "accepted_groups": counts.get("accepted", 0),
            "group_states": counts,
            "unresolved_attempts": sorted(unresolved),
        }

    def _node_snapshot(self, **kwargs) -> dict:
        """Merge slot authorities while keeping physical device identities."""
        snapshots = {}
        for supervisor in self.nodes.values():
            slot = getattr(supervisor, "slot", 0)
            if slot not in snapshots:
                snapshots[slot] = supervisor.snapshot(**kwargs)
        merged = dict(next(iter(snapshots.values())))
        merged["executions"] = [row for snap in snapshots.values() for row in snap["executions"]]
        merged["devices"] = [
            {**device, "slot": slot}
            for slot, snap in snapshots.items() for device in snap["devices"]
        ]
        admission = dict(merged["admission"])
        for key, value in admission.items():
            if isinstance(value, list):
                items = [item for snap in snapshots.values()
                         for item in snap["admission"].get(key, [])]
                if key == "owners":
                    admission[key] = list({content_hash(item): item for item in items}.values())
                else:
                    admission[key] = sorted(set(items))
        admission["allow_new"] = any(snap["admission"]["allow_new"] for snap in snapshots.values())
        merged["admission"] = admission
        return merged

    def snapshot(self) -> dict:
        # Keep current resource owners visible, but do not send unrelated
        # historical campaigns through every control-plane observation.
        node = self._node_snapshot(
            active_only=True, bindings=tuple(j.binding.sha256 for j in self.jobs)
        )
        node["local_supervision"] = self._supervision.snapshot()
        inflight = [spec.binding.attempt_id for spec in self.publisher.inflight_specs]
        pending = [
            job.binding.attempt_id
            for job in self.jobs
            if job.binding.sha256 in self._publication_outcomes
        ]
        pending = sorted(set(pending) | {
            binding.attempt_id for binding in self._pending_releases.values()
        } | {
            op["binding"].attempt_id for op in self._publication_calls.values()
        })
        publication = {
            "inflight_attempt_id": inflight[0] if inflight else None,
            "inflight_attempt_ids": inflight,
            "pending_commit_attempt_ids": pending,
            "worker_limit": self.publication_workers,
            "workers_closed": self.publisher.closed,
            "inflight_status": self.publisher.inflight_status,
            "recent_phase_seconds": list(
                getattr(self, "_publication_recent_phase_seconds", [])
            ),
            "execution_slot_limit": len(self.nodes),
            "buffer_waiting": {
                digest: row["reason"]
                for digest, row in self._publication_buffer_waiting.items()
            },
            "storage_waiting_gpu_uuids": sorted({_physical_uuid(k) for k in self._storage_waiting}),
            "storage_waiting_lane_keys": sorted(self._storage_waiting),
            "capacity_pending_limit": self.store.budget.max_pending_attempts
            if self.store.budget is not None else None,
        }
        if self.queue_ledger is not None:
            science = self.queue_ledger.snapshot()
            return {
                "campaign": science,
                "batch": self._completion(self.queue_ledger, node),
                "attempts": self._attempt_status(self.queue_ledger, node),
                "node": node,
                "admission": node["admission"],
                "coordinator_available": self.queue_ledger.available,
                "control_transport": self.queue_ledger.transport_status(),
                "publication": publication,
                "formal_results_added": 0,
                "independent_scientific_scoring": False,
            }
        with Ledger(self.ledger_path, self.protocol, readonly=True) as ledger:
            ledger.db.execute("BEGIN")
            science = ledger.snapshot()
            batch = self._completion(ledger, node)
            attempts = self._attempt_status(ledger, node)
            admission = node["admission"]
            publications = ledger.publication_jobs()
        publication = {
            **publication,
            "jobs": [
                {
                    "attempt_id": p["binding"].attempt_id,
                    "status": p["status"],
                    "error": p["error"],
                    "retry_after": p["retry_after"],
                }
                for p in publications
            ],
        }
        if self.protocol.document["evidence_tier"] == "engineering":
            science["completed_smokes"] = science.pop("accepted_groups")
            return {
                "qualification": science,
                "admission": admission,
                "batch": batch,
                "attempts": attempts,
                "node": node,
                "publication": publication,
                "formal_results_added": 0,
                "independent_scientific_scoring": False,
                "native_batch_qualified": False,
            }
        if self.protocol.document["evidence_tier"] == "live":
            return {
                "execution_acceptance": science,
                "admission": admission,
                "batch": batch,
                "attempts": attempts,
                "node": node,
                "publication": publication,
                "independent_scientific_scoring": False,
                "acceptance_scope": "delivery_and_recorded_task_facts",
                "historical_exclusion": self.accepted_index.report(
                    self.protocol.group_keys()
                )
                if self.accepted_index is not None
                else None,
            }
        return {
            "science": science,
            "admission": admission,
            "batch": batch,
            "attempts": attempts,
            "node": node,
            "publication": publication,
            "qualification": "reference_not_live_qualified",
        }


def _notify(message: str) -> None:
    address = os.environ.get("NOTIFY_SOCKET")
    if address:
        if address.startswith("@"):
            address = "\0" + address[1:]
        with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as client:
            client.settimeout(1)
            client.sendto(message.encode(), address)


def _transient_control_error(exc: Exception) -> bool:
    """Only known resource/transport interruptions permit another reconciliation."""
    if isinstance(exc, PairAdmissionWaiting):
        # VRAM admission waits reconcile the same persisted owner; they must
        # not interrupt other lanes or bypass the slot resource gates.
        return True
    if isinstance(exc, AdmissionBlocked) and str(exc) == "GPU operation already in progress":
        # Paired slots share one physical lock. Retry the same persisted owner;
        # identity/admission failures with other reasons remain fatal.
        return True
    return isinstance(
        exc, (TimeoutError, ConnectionError, BlockingIOError, InterruptedError)
    ) or (
        isinstance(exc, OSError)
        and exc.errno in {errno.EAGAIN, errno.EINTR, errno.ESTALE}
    )


def _persist_status(controller, snapshot: dict) -> None:
    write_json(controller.state_dir / "status.json", snapshot, replace=True)
    controller._last_status = snapshot
    queue = getattr(controller, "queue_ledger", None)
    if queue is not None:
        with suppress(ConnectionError):
            queue.report_node(snapshot)


def _control_io_status(controller) -> dict:
    """Running IO and completed results have different stop/recovery behavior."""
    status = {"inflight_gpu_uuids": [], "pending_gpu_uuids": []}
    for uuid, (_, _, future) in getattr(controller, "_inflight", {}).items():
        field = "pending_gpu_uuids" if future.done() else "inflight_gpu_uuids"
        status[field].append(uuid)
    return {
        **{field: sorted({_physical_uuid(key) for key in keys})
           for field, keys in status.items()},
        **{field.replace("gpu_uuids", "lane_keys"): sorted(keys)
           for field, keys in status.items()},
    }


def _final_status(
    controller, snapshot: dict, *, workers_closed=None, close_workers=False,
    stop_reason: str = "control_exit", stop_signal: str | None = None,
) -> dict:
    """Refresh durable facts after draining/closing, then publish one stop report.

    A signal can arrive between committing a receipt and emitting the next tick.
    The last running snapshot therefore cannot serve as a completion certificate.
    """
    queue = getattr(controller, "queue_ledger", None)
    if queue is not None:
        queue.end_tick()
        queue.begin_tick()
    try:
        try:
            snapshot.update(controller.snapshot())
            snapshot.pop("status_refresh_error", None)
        except Exception as exc:
            snapshot["status_refresh_error"] = f"{type(exc).__name__}: {exc}"
        snapshot.update(_control_io_status(controller))
        shutdown_error = None
        publisher = getattr(controller, "publisher", None)
        if close_workers and publisher is not None and work_drained(snapshot):
            try:
                publisher.close()
            except Exception as exc:
                shutdown_error = exc
                snapshot["publisher_close_error"] = f"{type(exc).__name__}: {exc}"
            workers_closed = publisher.closed
        if workers_closed is not None:
            snapshot.setdefault("publication", {})["workers_closed"] = workers_closed
        verified = terminal_ready(snapshot)
        stopped_at = time.time()
        previous_phase = snapshot.get("controller", {}).get("phase", "active")
        snapshot["controller"] = {
            "pid": os.getpid(),
            "state": "stopped",
            "terminal_verified": verified,
            "outcome": "accepted"
            if verified and snapshot["batch"].get("successful")
            else "blocked"
            if verified
            else "interrupted",
            # Keep the legacy outcome vocabulary for existing consumers. It is
            # a completion projection, not evidence that a signal was received.
            "stop_reason": stop_reason,
            "stop_signal": stop_signal,
            "previous_phase": previous_phase,
            "stopped_at_unix": stopped_at,
            "ledger_writer": "coordinator" if queue is not None else "control_loop",
            "control_dir": str(controller.state_dir),
        }
        snapshot["observed_at_unix"] = stopped_at
        _persist_status(controller, snapshot)
        if shutdown_error is not None:
            raise shutdown_error
        return snapshot
    finally:
        if queue is not None:
            queue.end_tick()


def serve(
    controller: BatchController,
    *,
    poll_s: float,
    once: bool = False,
    watch: bool = False,
) -> dict:
    """One control loop, bounded node IO, independent supervised publication.

    Only step_gpu writes Ledger. Transient control errors reconcile the same
    attempt with capped backoff, never another rollout. Other lanes keep
    progressing. Fatal errors drain healthy lanes. Exit is not cleanup evidence.
    """
    if once and watch:
        raise ValueError("once and watch are mutually exclusive")
    if (
        type(poll_s) not in (int, float)
        or not math.isfinite(poll_s)
        or not 0 < poll_s <= 5
    ):
        raise ValueError("poll interval must be in (0, 5] seconds")
    stop = threading.Event()
    stop_signal: str | None = None

    def request_stop(signum: int, _frame: object) -> None:
        nonlocal stop_signal
        stop_signal = signal.Signals(signum).name
        stop.set()

    old = {}
    if threading.current_thread() is threading.main_thread():
        for sig in (signal.SIGTERM, signal.SIGINT):
            old[sig] = signal.signal(sig, request_stop)
    lanes = {}
    retry_at: dict[str, float] = {}
    retry_counts: dict[str, int] = {}
    retry_delays: dict[str, float] = {}
    snapshot = {}
    snapshot_retry_at = 0.0
    snapshot_retry_delay = 1.0
    snapshot_retry_reason = None
    stop_reason = "operator_stop"
    try:
        _notify("READY=1")
        while not stop.is_set():
            queue = getattr(controller, "queue_ledger", None)
            if queue is not None:
                queue.begin_tick()
            now = time.monotonic()
            failed = any(lane["state"] == "controller_error" for lane in lanes.values())
            for uuid in controller.nodes:
                lane = lanes.get(uuid, {})
                if failed and (
                    once
                    or lane.get("state")
                    in {
                        "controller_error",
                        "accepted",
                        "blocked",
                        "retryable",
                        "drained",
                        "no_claimable_job",
                    }
                ):
                    continue
                if now < retry_at.get(uuid, 0):
                    continue
                try:
                    if failed:
                        lanes[uuid] = controller.step_gpu(uuid, allow_new=False)
                    elif uuid in retry_at:
                        retry_counts[uuid] = retry_counts.get(uuid, 0) + 1
                        lanes[uuid] = controller.step_gpu(uuid, reconcile=True)
                    else:
                        lanes[uuid] = controller.step_gpu(uuid)
                    retry_at.pop(uuid, None)
                    retry_delays.pop(uuid, None)
                except Exception as exc:
                    recoverable = _transient_control_error(exc)
                    retry = not once and recoverable
                    lanes[uuid] = {
                        "state": "controller_retry" if retry else "controller_error",
                        "reason": f"{type(exc).__name__}: {exc}",
                        "retryable": recoverable,
                    }
                    if retry:
                        delay = retry_delays.get(uuid, 1.0)
                        retry_at[uuid] = now + delay
                        retry_delays[uuid] = min(delay * 2, 30.0)
                        lanes[uuid]["retry_after_unix"] = time.time() + delay
                    else:
                        failed = True
            snapshot_error = (
                snapshot_retry_reason
                if queue is not None and not queue.available
                and time.monotonic() < snapshot_retry_at
                else None
            )
            if snapshot_error is None:
                try:
                    state = controller.snapshot()
                except ConnectionError as exc:
                    if queue is None or once:
                        raise
                    from robotactile.coordinator import QueueViewPending

                    # A lost write acknowledgement requires a fresh node_view;
                    # never relax QueueLedger's dirty-cache check to build this
                    # status. Keep the same controller and physical owners alive
                    # while the existing offline path pauses new claims.
                    if not isinstance(exc, QueueViewPending):
                        queue.available = False
                    snapshot_error = f"{type(exc).__name__}: {exc}"
                    snapshot_retry_reason = snapshot_error
                    if isinstance(exc, QueueViewPending):
                        snapshot_retry_at = 0.0
                    else:
                        snapshot_retry_at = time.monotonic() + snapshot_retry_delay
                        snapshot_retry_delay = min(snapshot_retry_delay * 2, 30.0)
                else:
                    snapshot_retry_reason = None
                    snapshot_retry_at = 0.0
                    snapshot_retry_delay = 1.0
            if snapshot_error is not None:
                if snapshot:
                    # Retain the scientific observation timestamp. A separate
                    # heartbeat reports liveness without making historical
                    # science fields fresh or issuing a completion certificate.
                    snapshot = {
                        **snapshot,
                        "lanes": lanes,
                        "controller_retry_counts": dict(retry_counts),
                        **_control_io_status(controller),
                        "coordinator_available": False,
                        "status_refresh_error": snapshot_error,
                        "snapshot_last_success_at_unix": snapshot.get(
                            "snapshot_last_success_at_unix", snapshot["observed_at_unix"]
                        ),
                        "controller_heartbeat_at_unix": time.time(),
                    }
                    _persist_status(controller, snapshot)
                queue.end_tick()
                _notify("WATCHDOG=1")
                stop.wait(poll_s)
                continue
            io_status = _control_io_status(controller)
            inflight = io_status["inflight_gpu_uuids"]
            finished = (
                work_drained({**state, **io_status, "lanes": lanes})
                and not retry_at
                and not failed
            )
            # Resource exhaustion is an admission state, not a controller exit.
            # step_gpu retains the same owner and bounded refresh backoff.
            resource_waiting = (
                any(lane["state"] in {"resource_wait", "resource_blocked"} for lane in lanes.values())
                and all(
                    lane["state"]
                    in {
                        "resource_blocked",
                        "resource_wait",
                        "no_claimable_job",
                        "drained",
                        "accepted",
                        "blocked",
                    }
                    for lane in lanes.values()
                )
                and not state.get("publication", {}).get("inflight_attempt_id")
                and not state.get("publication", {}).get("pending_commit_attempt_ids")
            )
            snapshot = {
                **state,
                "lanes": lanes,
                "controller_retry_counts": dict(retry_counts),
                **io_status,
                "controller": {
                    "pid": os.getpid(),
                    "state": "running",
                    "phase": "resource_wait" if resource_waiting else "active",
                    "ledger_writer": "coordinator"
                    if queue is not None
                    else "control_loop",
                    "control_dir": str(controller.state_dir),
                },
                "observed_at_unix": time.time(),
            }
            _persist_status(controller, snapshot)
            if queue is not None:
                queue.end_tick()
            _notify("WATCHDOG=1")
            if (
                (
                    failed
                    and not inflight
                    and not any(
                        lane["state"] in {"running", "finalizing"}
                        for lane in lanes.values()
                    )
                )
                or once
                or (not once and not watch and finished)
            ):
                stop_reason = "controller_error" if failed else "single_tick" if once else "completed"
                return snapshot
            stop.wait(poll_s)
        return snapshot
    except BaseException:
        stop_reason = "control_exception"
        raise
    finally:
        _notify("STOPPING=1")
        try:
            if snapshot:
                _final_status(
                    controller, snapshot, close_workers=not once,
                    stop_reason=stop_reason, stop_signal=stop_signal,
                )
        finally:
            for sig, handler in old.items():
                signal.signal(sig, handler)


def run_config(
    path: Path,
    *,
    once: bool = False,
    watch: bool = False,
    recover_boot: bool = False,
    runtime_path: Path | None = None,
    expected_plan_sha256: str | None = None,
    expected_runtime_sha256: str | None = None,
    control_dir: Path | None = None,
) -> dict:
    """Run an immutable plan with an optional node-local control-state location."""
    config = read_json(path)
    options = dict(
        once=once,
        watch=watch,
        recover_boot=recover_boot,
        runtime_path=runtime_path,
        expected_plan_sha256=expected_plan_sha256,
        expected_runtime_sha256=expected_runtime_sha256,
    )
    if config.get("schema") == "robotactile.queue-node.v1":
        # A queue node has no static jobs; retain its explicit local state path.
        return _run_config(config, control_dir=control_dir, **options)
    if control_dir is None or not config.get("jobs"):
        return _run_config(config, **options)
    from robotactile.control_state import control_state

    with control_state(Path(config["controller_state"]), control_dir) as resolved:
        return _run_config(config, control_dir=resolved, **options)


def _configured_validator(
    reference: str, sha256: str, max_condition_bytes: int | None = None
):
    validator = load_component(reference, sha256)
    return (
        partial(validator, max_condition_bytes=max_condition_bytes)
        if max_condition_bytes is not None
        else validator
    )


def validate_execution_config(
    config: dict, runtimes: dict[str, PythonRuntime] | None = None
) -> str:
    """Validate execution infrastructure before constructing or probing executors."""
    backend = config.get("executor_backend", "container")
    if backend not in ("systemd", "container"):
        raise ValueError("executor_backend must be 'systemd' or 'container'")
    if backend == "systemd" and runtimes and "probe" in runtimes:
        raise ValueError(
            "probe runtime profiles require the container backend; systemd uses its provisioned environment"
        )
    return backend


def _assemble_controller(
    config: dict,
    *,
    protocol: FrozenProtocol,
    jobs: tuple[Job, ...],
    gpu_uuids: Iterable[str],
    runner_paths: Iterable[str],
    runtimes: dict[str, PythonRuntime],
    recover_boot: bool,
    control_dir: Path | None,
    max_condition_bytes: int | None,
    accepted_index: AcceptedIndex | None = None,
    queue_ledger=None,
    lane_specs: Iterable[tuple[str, int, bool, bool]] | None = None,
    slot_policy: dict | None = None,
) -> BatchController:
    """Shared static/queue assembly; all runtime conflicts precede GPU preflight."""
    backend = validate_execution_config(config, runtimes)
    worker_runtime = runtimes.get("worker")
    if worker_runtime is not None and any(
        path != worker_runtime.python for path in runner_paths
    ):
        raise ValueError(
            "worker runtime python must match the immutable binding.runner_path"
        )
    for job in jobs:
        resolve_identity(job.user)
    probe_user = config.get("probe_user")
    resolve_identity(probe_user)
    probe_runtime = runtimes.get("probe")
    probe_python = (
        probe_runtime.python
        if probe_runtime is not None
        else config.get("probe_python", sys.executable)
    )
    limits = Limits(**config["limits"])
    retry = RetryPolicy(
        **{
            **config["retry"],
            "retryable_codes": frozenset(config["retry"]["retryable_codes"]),
        }
    )
    publication_workers = config.get("publication_workers", 2)
    if type(publication_workers) is not int or publication_workers < 1:
        raise ValueError("publication_workers must be a positive integer")
    store = ArtifactStore(
        Path(config["artifact_store"]),
        validator=_configured_validator(
            config["validator"], config["validator_sha256"], max_condition_bytes
        ),
        validator_sha256=config["validator_sha256"],
        max_files=config["max_files"],
        max_bytes=config["max_bytes"],
        budget=StorageBudget(**config["storage_budget"]),
    )
    root = Path(config["node_state"])
    _private(root)
    nodes = {}
    specs = tuple(lane_specs) if lane_specs is not None else tuple(
        (gpu_uuid, 0, False, True) for gpu_uuid in dict.fromkeys(gpu_uuids)
    )
    for gpu_uuid, slot, paired, enabled in specs:
        settings = (slot_policy or {}).get(gpu_uuid, {})
        effective_probe_runtime = probe_runtime
        if settings.get("independent"):
            # Infrastructure probes follow the newly deployed controller. The
            # frozen worker runtime and its source precedence remain unchanged.
            original_probe = probe_runtime or PythonRuntime(python=probe_python)
            effective_probe_runtime = replace(
                original_probe,
                pythonpath=(str(Path(__file__).resolve().parents[1]),
                            *original_probe.pythonpath),
            )
        if backend == "container":
            from robotactile.container_executor import ContainerExecutor

            executor = ContainerExecutor(
                limits,
                state_dir=root / "container-executions",
                probe_python=probe_python,
                probe_user=probe_user,
                **(
                    {"probe_runtime": effective_probe_runtime}
                    if effective_probe_runtime is not None
                    else {}
                ),
            )
        else:
            executor = LinuxExecutor(
                limits, probe_python=probe_python, probe_user=probe_user
            )
        executor.preflight()
        lane_key = gpu_uuid if slot == 0 else f"{gpu_uuid}#{slot}"
        nodes[lane_key] = NodeSupervisor(
            root, config["node_id"], executor, recover_boot=recover_boot,
            slot=slot, paired=paired,
            independent=(slot_policy or {}).get(gpu_uuid, {}).get("independent", False),
            share_busy=(slot_policy or {}).get(gpu_uuid, {}).get("share_busy", False),
        )
    controller = BatchController(
        protocol=protocol,
        state_dir=control_dir or Path(config["controller_state"]),
        exchange_dir=Path(config["exchange_dir"]),
        jobs=jobs,
        nodes=nodes,
        store=store,
        queue_ledger=queue_ledger,
        accepted_index=accepted_index,
        worker_runtime=worker_runtime,
        publication_workers=publication_workers,
        validator_factory=ValidatorFactory(
            "robotactile.controller",
            "_configured_validator",
            {
                "reference": config["validator"],
                "sha256": config["validator_sha256"],
                "max_condition_bytes": max_condition_bytes,
            },
        ),
        retry=retry,
    )
    controller._disabled_lanes = {
        uuid if slot == 0 else f"{uuid}#{slot}"
        for uuid, slot, _, enabled in specs if not enabled
    }
    return controller


def _run_config(
    config: dict,
    *,
    once=False,
    watch=False,
    recover_boot=False,
    runtime_path=None,
    expected_plan_sha256=None,
    expected_runtime_sha256=None,
    control_dir=None,
) -> dict:
    """Explicit node execution; evidence scope is fixed by the shared validator."""
    if expected_plan_sha256 is not None:
        require_sha256(expected_plan_sha256)
        if content_hash(config) != expected_plan_sha256:
            raise ValueError("node plan differs from the dispatched identity")
    if expected_runtime_sha256 is not None and runtime_path is None:
        raise ValueError("a pinned runtime requires runtime_path")
    if config.get("schema") == "robotactile.queue-node.v1":
        return _run_queue_config(
            config,
            once=once,
            watch=watch,
            recover_boot=recover_boot,
            runtime_path=runtime_path,
            expected_runtime_sha256=expected_runtime_sha256,
            control_dir=control_dir,
        )
    if config.get("schema") != "robotactile.supervised-plan.v1":
        raise ValueError("unknown supervised plan schema")
    from robotactile.qualification_runtime import supervised_protocol

    validate_execution_config(config)
    protocol = supervised_protocol(config)
    tier = protocol.document["evidence_tier"]
    accepted_index = plan_accepted_index(config)
    if not config["jobs"]:
        if accepted_index is None:
            raise ValueError("empty plans require explicit historical exclusion")
        exclusion = accepted_index.report(protocol.group_keys())
        complete = not exclusion["pending_groups"]
        return {
            "state": "no_pending_placements"
            if complete
            else "unassigned_pending_groups",
            "batch": {
                "planned_groups": 0,
                "accepted_groups": 0,
                "terminal": complete,
                "successful": complete,
                "unresolved_attempts": [],
            },
            "historical_exclusion": exclusion,
            "independent_scientific_scoring": False,
            "inflight_gpu_uuids": [],
        }
    jobs = tuple(
        Job(**{**j, "binding": ExecutionBinding.from_dict(j["binding"])})
        for j in config["jobs"]
    )
    runtimes = (
        load_runtimes(runtime_path, expected_sha256=expected_runtime_sha256)
        if runtime_path is not None
        else {}
    )
    controller = _assemble_controller(
        config,
        protocol=protocol,
        jobs=jobs,
        gpu_uuids=(job.gpu_uuid for job in jobs),
        runner_paths=(job.binding.runner_path for job in jobs),
        runtimes=runtimes,
        recover_boot=recover_boot,
        control_dir=control_dir,
        max_condition_bytes=config["max_bytes"]
        if tier in {"engineering", "live"}
        else None,
        accepted_index=accepted_index,
    )
    try:
        # Obtain the controller lock before updating infrastructure budgets.
        controller.store.configure_budget(StorageBudget(**config["storage_budget"]))
        return serve(controller, poll_s=config["poll_s"], once=once, watch=watch)
    finally:
        controller.close()


def _run_queue_config(
    config,
    *,
    once,
    watch,
    recover_boot,
    runtime_path,
    expected_runtime_sha256,
    control_dir,
):
    from robotactile.coordinator import QueueLedger

    token_path = Path(config["token_file"])
    info = token_path.lstat()
    if (
        not stat.S_ISREG(info.st_mode)
        or info.st_uid != os.geteuid()
        or info.st_mode & 0o077
    ):
        raise ValueError("node coordinator token must be an owned private regular file")
    queue = QueueLedger(
        config["coordinator_url"],
        config["node_id"],
        token=token_path.read_text().strip(),
        expected_sha256=config["queue_sha256"],
    )
    from robotactile.control_state import queue_handoff

    with queue_handoff(queue.execution_plan, queue.node_id) as proof:
        proof = {**proof, "queue_sha256": config["queue_sha256"]}
        if queue.node_id not in queue.plan["nodes"]:
            proof["execution_topology_sha256"] = queue.topology_sha256
        queue.enroll(proof)
        return _serve_queue_node(
            queue,
            once=once,
            watch=watch,
            recover_boot=recover_boot,
            runtime_path=runtime_path,
            expected_runtime_sha256=expected_runtime_sha256,
            control_dir=control_dir,
        )


def _serve_queue_node(
    queue,
    *,
    once,
    watch,
    recover_boot,
    runtime_path,
    expected_runtime_sha256,
    control_dir,
):
    infra = queue.execution_plan["nodes"][queue.node_id]
    policy = queue.lane_policy
    lane_specs = []
    slot_policy = {}
    for lane in infra["lanes"]:
        enabled = policy.allows(queue.node_id, lane["gpu"], 0)
        slots = policy.slots(queue.node_id) if enabled else 1
        slot_policy[lane["gpu_uuid"]] = {
            "independent": enabled and policy.independent(queue.node_id),
            "share_busy": enabled and policy.shares_busy(queue.node_id, lane["gpu"]),
        }
        for slot in range(slots):
            lane_specs.append((lane["gpu_uuid"], slot, slots > 1, enabled))
    runtimes = (
        load_runtimes(runtime_path, expected_sha256=expected_runtime_sha256)
        if runtime_path is not None
        else {}
    )
    runner_paths = (
        profile["binding_defaults"]["runner_path"]
        for context in queue.execution_plan["contexts"]
        if (profile := context["profiles"].get(queue.node_id)) is not None
    )
    controller = _assemble_controller(
        infra,
        protocol=next(iter(queue.protocols.values())),
        jobs=(),
        gpu_uuids=(lane["gpu_uuid"] for lane in infra["lanes"]),
        lane_specs=lane_specs,
        slot_policy=slot_policy,
        runner_paths=runner_paths,
        runtimes=runtimes,
        recover_boot=recover_boot,
        control_dir=control_dir,
        max_condition_bytes=infra["max_bytes"],
        queue_ledger=queue,
    )
    try:
        return serve(controller, poll_s=infra["poll_s"], once=once, watch=watch)
    finally:
        controller.close()
