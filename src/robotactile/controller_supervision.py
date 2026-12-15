"""Local worker supervision, independent of central RPC and publication.

This is the existing per-lane observer owned by BatchController, not a scheduler.
The controller supplies its observation callback and owns startup and shutdown.
"""

from __future__ import annotations

import threading
import time
from concurrent.futures import Future
from typing import TYPE_CHECKING

from robotactile.results import ExecutionOwner
from robotactile.supervisor import AdmissionBlocked, NodeSupervisor

if TYPE_CHECKING:
    from robotactile.controller import Job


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
            previous = self._lanes.get(owner.gpu_uuid)
            if previous is not None:
                if previous["owner"] == owner:
                    if previous["job"] != job or previous["node"] is not node:
                        raise ValueError("local supervision identity changed")
                    return
                if not previous["terminal"] or previous["waiter"] is not None:
                    raise AdmissionBlocked("previous local owner has not finished")
            self._lanes[owner.gpu_uuid] = {
                "node": node, "job": job, "owner": owner,
                "latest": None, "waiter": None, "terminal": False, "progress": None,
                "health": {"owner_sha256": owner.sha256, "last_success_monotonic": None,
                           "last_success_duration_s": None,
                           "observation_duration_s": None, "observation_error": None,
                           "last_worker_sequence": None, "consumed_sequence": None},
            }
            node.supervision_health[owner.gpu_uuid] = self._lanes[owner.gpu_uuid]["health"]
            if previous is None:
                thread = threading.Thread(
                    target=self._run, args=(owner.gpu_uuid,),
                    name=f"robotactile-local-{owner.gpu_uuid}", daemon=True,
                )
                self._threads.append(thread)
                thread.start()
            self._condition.notify_all()

    def sample(self, node: NodeSupervisor, job: Job, owner: ExecutionOwner) -> Future:
        self.watch(node, job, owner)
        with self._condition:
            lane = self._lanes[owner.gpu_uuid]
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
