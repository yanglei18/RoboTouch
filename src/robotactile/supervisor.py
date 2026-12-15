"""Persistent node admission and bounded cleanup, independent of scientific scoring.

This local reference controller is driven by explicit ticks; it is not an installed
daemon or a remote API. One administrator-owned state directory must serve the
entire physical node. Current-UID execution is supported for trusted workers.
Only the concrete Linux executor supplies production observations; tests inject a
fake executor. Neither implementation imports CUDA into this process.
"""

from __future__ import annotations

import fcntl
import json
import math
import os
import sqlite3
import stat
import time
from contextlib import contextmanager
from dataclasses import asdict
from pathlib import Path
from typing import Callable, Iterator

from robotactile.linux_executor import GPUState, LinuxExecutor, Recipe, UnitState
from robotactile.protocol import content_hash
from robotactile.results import CleanupReceipt, ExecutionBinding, ExecutionOwner, SlotCleanupReceipt
from robotactile.slot_resources import evaluate_slot_budget


class AdmissionBlocked(RuntimeError):
    """Do not launch a replacement or infer device availability from this error."""


class PairAdmissionWaiting(AdmissionBlocked):
    """Keep an unlaunched claim until the previous physical GPU pair releases."""


class NodeSupervisor:
    """Serialize by UUID, persist before side effects, and fail closed on uncertainty.

    Controller order: ledger.claim -> prepare -> ledger.bind_execution -> launch.
    A receipt from tick/recheck is passed to ledger.reconcile with the original
    attempt's results/failure. A cleanup receipt alone never accepts a result.
    The protected local state is the trust boundary, not the receipt digest.
    """

    def __init__(
        self,
        state_dir: Path,
        node_id: str,
        executor: LinuxExecutor,
        *,
        clock: Callable[[], float] = time.monotonic,
        wall_clock: Callable[[], float] = time.time,
        recover_boot: bool = False,
        slot: int = 0,
        paired: bool = False,
        independent: bool = False,
        share_busy: bool = False,
    ) -> None:
        if type(recover_boot) is not bool:
            raise ValueError("recover_boot must be an explicit boolean")
        if type(slot) is not int or slot not in (0, 1) or (slot and not paired):
            raise ValueError("slot must be 0 or an explicitly paired slot 1")
        self.slot, self.paired = slot, paired
        if (type(independent) is not bool or type(share_busy) is not bool
                or (independent and not paired) or (share_busy and not independent)):
            raise ValueError("independent shared slots require explicit paired policy")
        self.independent, self.share_busy = independent, share_busy
        self._slot_memory: dict[str, dict] = {}
        self.root = Path(state_dir)
        self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
        info = self.root.lstat()
        if (
            not stat.S_ISDIR(info.st_mode)
            or info.st_uid != os.geteuid()
            or stat.S_IMODE(info.st_mode) & 0o077
        ):
            raise AdmissionBlocked("node state must be a private, owned directory")
        if not isinstance(node_id, str) or not node_id.strip():
            raise ValueError("stable physical node identity required")
        self.node_id, self.executor = node_id, executor
        self.clock, self.wall_clock = clock, wall_clock
        self.boot_id = executor.boot_id()
        self.machine_id = executor.machine_id()
        if not self.boot_id or not self.machine_id:
            raise AdmissionBlocked("host boot/machine identity unavailable")
        self.database = self.root / ("node.sqlite" if slot == 0 else "node-slot-1.sqlite")
        self.supervision_health: dict[str, dict] = {}
        if self.database.is_symlink():
            raise AdmissionBlocked("node database must not be a symlink")
        with self._policy_gate(), self._db() as db:
            version = db.execute("PRAGMA user_version").fetchone()[0]
            if version not in (0, 1, 2, 3):
                raise AdmissionBlocked("unsupported node schema version")
            db.execute("CREATE TABLE IF NOT EXISTS metadata (identity TEXT NOT NULL)")
            db.execute(
                "CREATE TABLE IF NOT EXISTS devices (uuid TEXT PRIMARY KEY, "
                "generation INTEGER NOT NULL, admission TEXT NOT NULL, current TEXT)"
            )
            db.execute(
                "CREATE TABLE IF NOT EXISTS executions (binding TEXT PRIMARY KEY, "
                "owner TEXT NOT NULL, record TEXT NOT NULL)"
            )
            db.execute(
                "CREATE TABLE IF NOT EXISTS cleanup_drain (binding TEXT PRIMARY KEY)"
            )
            if "observation" not in {
                row["name"] for row in db.execute("PRAGMA table_info(devices)")
            }:
                db.execute("ALTER TABLE devices ADD COLUMN observation TEXT")
            current = [node_id, self.boot_id, executor.limits.sha256, self.machine_id]
            identity = json.dumps(current)
            saved = db.execute("SELECT identity FROM metadata").fetchone()
            if saved:
                previous = json.loads(saved[0])
                # A v1 store must enroll the machine on its original boot. Never
                # infer a historical physical identity after the host has changed.
                if version == 1 and previous == current[:3]:
                    previous = current
                if len(previous) != 4 or any(
                    previous[i] != current[i] for i in (0, 2, 3)
                ):
                    raise AdmissionBlocked(
                        "node/machine/policy mismatch or unenrolled v1 store; "
                        "explicit recovery cannot substitute host identity"
                    )
                if previous[1] != self.boot_id:
                    if not recover_boot:
                        raise AdmissionBlocked(
                            "boot changed; explicit recovery is required"
                        )
                    # One transaction closes every old generation before any OS
                    # operation. No old monotonic deadline survives the new boot.
                    for device in db.execute("SELECT * FROM devices").fetchall():
                        row = db.execute(
                            "SELECT record FROM executions WHERE binding=?",
                            (device["current"],),
                        ).fetchone()
                        admission = "boot_recheck"
                        if row:
                            record = json.loads(row["record"])
                            receipt = record["receipt"]
                            record.update(launch_closed=True, retired_boot=self.boot_id)
                            if (
                                not receipt
                                or not CleanupReceipt.from_dict(receipt).verified
                            ):
                                record.update(receipt=None, stage="boot_recovery")
                                record["reason"] = record["reason"] or "host_reboot"
                                admission = "quarantined"
                            db.execute(
                                "UPDATE executions SET record=? WHERE binding=?",
                                (json.dumps(record), device["current"]),
                            )
                        db.execute(
                            "UPDATE devices SET admission=?,observation=NULL WHERE uuid=?",
                            (admission, device["uuid"]),
                        )
                db.execute("UPDATE metadata SET identity=?", (identity,))
            if not saved:
                db.execute("INSERT INTO metadata VALUES (?)", (identity,))
            db.execute("PRAGMA user_version=3")
            if version < 3:
                db.execute(
                    "UPDATE devices SET admission='boot_recheck' WHERE admission='available'"
                )
            # v2's node-wide wave is no longer a second resource authority.
            # Retain its schema for old readers; owner evidence stays in executions.
            db.execute("DELETE FROM cleanup_drain")

    @contextmanager
    def _policy_gate(self, *, exclusive: bool = False) -> Iterator[None]:
        fd = os.open(
            self.root / "policy.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600
        )
        try:
            info = os.fstat(fd)
            if (
                not stat.S_ISREG(info.st_mode)
                or info.st_uid != os.geteuid()
                or info.st_nlink != 1
            ):
                raise AdmissionBlocked("policy gate must be an owned regular file")
            try:
                fcntl.flock(
                    fd, (fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH) | fcntl.LOCK_NB
                )
            except BlockingIOError as exc:
                raise AdmissionBlocked(
                    "node policy change or GPU operation already in progress"
                ) from exc
            yield
        finally:
            os.close(fd)

    def _assert_identity(self, db: sqlite3.Connection) -> None:
        if (
            self.executor.boot_id() != self.boot_id
            or self.executor.machine_id() != self.machine_id
        ):
            raise AdmissionBlocked(
                "host boot/machine changed; explicit recovery required"
            )
        identity = json.loads(db.execute("SELECT identity FROM metadata").fetchone()[0])
        if identity != [
            self.node_id,
            self.boot_id,
            self.executor.limits.sha256,
            self.machine_id,
        ]:
            raise AdmissionBlocked("node identity changed; stale supervisor is fenced")

    def reconfigure_policy(self, executor: LinuxExecutor, *, reason: str) -> dict:
        """Explicitly migrate the same clean, idle authority; preserve all old owners."""
        if not isinstance(reason, str) or not reason.strip():
            raise ValueError("an explicit policy migration reason is required")
        with self._policy_gate(exclusive=True), self._db() as db:
            self._assert_identity(db)
            if (
                executor.boot_id() != self.boot_id
                or executor.machine_id() != self.machine_id
            ):
                raise AdmissionBlocked(
                    "policy migration requires the same boot and machine"
                )
            if executor.limits.sha256 == self.executor.limits.sha256:
                raise ValueError("policy migration requires different limits")
            for row in db.execute("SELECT record FROM executions"):
                record = json.loads(row["record"])
                receipt = record.get("receipt")
                if (
                    record.get("launch_closed") is not True
                    or not receipt
                    or not CleanupReceipt.from_dict(receipt).verified
                ):
                    raise AdmissionBlocked(
                        "policy migration requires every execution closed with verified cleanup"
                    )
            for row in db.execute("SELECT uuid FROM devices"):
                try:
                    probe = self.executor.probe(row["uuid"])
                except Exception as exc:
                    raise AdmissionBlocked(
                        "policy migration GPU probe unavailable"
                    ) from exc
                if not isinstance(probe, GPUState) or not probe.available:
                    raise AdmissionBlocked(
                        "policy migration requires every GPU empty and healthy"
                    )
            try:
                retired_probes = self.executor.retire_probes()
            except Exception as exc:
                raise AdmissionBlocked(
                    "policy migration probe retirement unavailable"
                ) from exc
            self._assert_identity(db)
            if (
                executor.boot_id() != self.boot_id
                or executor.machine_id() != self.machine_id
            ):
                raise AdmissionBlocked("host identity changed during policy migration")
            changed_at = self.wall_clock()
            if not math.isfinite(changed_at):
                raise ValueError("finite policy migration timestamp required")
            change = {
                "node_id": self.node_id,
                "boot_id": self.boot_id,
                "machine_id": self.machine_id,
                "previous_policy_sha256": self.executor.limits.sha256,
                "policy_sha256": executor.limits.sha256,
                "previous_limits": asdict(self.executor.limits),
                "limits": asdict(executor.limits),
                "reason": reason.strip(),
                "changed_at_unix": changed_at,
                "retired_probes": retired_probes,
            }
            db.execute(
                "CREATE TABLE IF NOT EXISTS policy_changes (document TEXT NOT NULL)"
            )
            db.execute("INSERT INTO policy_changes VALUES (?)", (json.dumps(change),))
            db.execute(
                "UPDATE metadata SET identity=?",
                (
                    json.dumps(
                        [
                            self.node_id,
                            self.boot_id,
                            executor.limits.sha256,
                            self.machine_id,
                        ]
                    ),
                ),
            )
            db.execute(
                "UPDATE devices SET current=NULL,admission='boot_recheck',observation=NULL"
            )
        self.executor = executor
        return change

    @contextmanager
    def _db(self, *, readonly: bool = False) -> Iterator[sqlite3.Connection]:
        db = (
            sqlite3.connect(
                self.database.resolve().as_uri() + "?mode=ro", uri=True, timeout=2
            )
            if readonly
            else sqlite3.connect(self.database, timeout=2)
        )
        db.row_factory = sqlite3.Row
        try:
            if not readonly:
                db.execute("PRAGMA synchronous=FULL")
            db.execute("BEGIN" if readonly else "BEGIN IMMEDIATE")
            yield db
            db.commit()
        except BaseException:
            db.rollback()
            raise
        finally:
            db.close()

    def _admission(self, db: sqlite3.Connection, gpu_uuid: str | None = None) -> dict:
        """Read the per-device projection; a GPU fence is not a node-wide drain."""
        devices = db.execute("SELECT * FROM devices ORDER BY uuid").fetchall()
        blocked = [d["uuid"] for d in devices if d["admission"] == "quarantined"]
        exhausted = []
        for device in devices:
            observed = (
                json.loads(device["observation"]) if device["observation"] else None
            )
            if (
                device["uuid"] in blocked
                and observed
                and observed.get("recovery_deadline_unix") is not None
                and self.wall_clock() >= observed["recovery_deadline_unix"]
            ):
                exhausted.append(device["uuid"])
        owners = []
        for device in devices:
            if device["uuid"] not in blocked or not device["current"]:
                continue
            row = db.execute(
                "SELECT owner,record FROM executions WHERE binding=?",
                (device["current"],),
            ).fetchone()
            if not row:
                raise AdmissionBlocked("persisted device owner is missing")
            record = json.loads(row["record"])
            receipt = record["receipt"]
            if not receipt or not CleanupReceipt.from_dict(receipt).verified:
                owners.append(json.loads(row["owner"]))
        allowed = (
            gpu_uuid not in blocked
            if gpu_uuid is not None
            else not devices or len(blocked) < len(devices)
        )
        return {
            "allow_new": allowed,
            "state": "partially_quarantined"
            if blocked and allowed
            else "quarantined"
            if blocked
            else "open",
            "reason": "awaiting_device_resource_cleanup" if blocked else None,
            "blocked_gpu_uuids": blocked,
            "reserved_gpu_uuids": [
                d["uuid"] for d in devices if d["admission"] == "reserved"
            ],
            "recheck_gpu_uuids": [
                d["uuid"]
                for d in devices
                if d["admission"] in {"quarantined", "boot_recheck"}
            ],
            "recovery_exhausted_gpu_uuids": exhausted,
            "owners": owners,
        }

    def admission(self, gpu_uuid: str | None = None) -> dict:
        """Read the node resource gate without acquiring the SQLite writer lock."""
        with self._db(readonly=True) as db:
            return self._admission(db, gpu_uuid)

    def _reduce_device(self, db: sqlite3.Connection, gpu_uuid: str) -> None:
        """Only writer of current admission, from current owner and observation."""
        device = db.execute(
            "SELECT * FROM devices WHERE uuid=?", (gpu_uuid,)
        ).fetchone()
        row = (
            db.execute(
                "SELECT record FROM executions WHERE binding=?", (device["current"],)
            ).fetchone()
            if device["current"]
            else None
        )
        if device["current"] and not row:
            raise AdmissionBlocked("persisted device owner is missing")
        record = json.loads(row["record"]) if row else None
        receipt = record["receipt"] if record else None
        observation = (
            json.loads(device["observation"]) if device["observation"] else None
        )
        if record and not receipt:
            admission = "quarantined" if record["launch_closed"] else "reserved"
        elif record and not CleanupReceipt.from_dict(receipt).verified:
            admission = "quarantined"
        elif observation is None:
            admission = "boot_recheck"
        else:
            current = (
                observation["boot_id"] == self.boot_id
                and observation["generation"] == device["generation"]
                and observation["binding_sha256"] == device["current"]
            )
            admission = (
                "available"
                if current and (
                    GPUState(**observation["facts"]).available
                    or self.independent and observation.get("slot_admissible") is True
                )
                else "quarantined"
            )
        db.execute("UPDATE devices SET admission=? WHERE uuid=?", (admission, gpu_uuid))

    def _record_probe(
        self, db: sqlite3.Connection, gpu_uuid: str, probe: GPUState
    ) -> None:
        device = db.execute(
            "SELECT * FROM devices WHERE uuid=?", (gpu_uuid,)
        ).fetchone()
        now = self.wall_clock()
        if not math.isfinite(now):
            raise ValueError("finite resource observation time required")
        previous = json.loads(device["observation"]) if device["observation"] else None
        # A finite infrastructure budget, not a renewed rollout deadline.
        deadline = (
            None
            if self._probe_admissible(gpu_uuid, probe)
            else (
                previous["recovery_deadline_unix"]
                if previous and previous.get("recovery_deadline_unix") is not None
                else self._recovery_deadline(now)
            )
        )
        observation = {
            "facts": asdict(probe),
            "occupancy": probe.occupancy,
            "health": probe.health,
            "boot_id": self.boot_id,
            "generation": device["generation"],
            "binding_sha256": device["current"],
            "observed_at_unix": now,
            "probe_sequence": previous.get("probe_sequence", 0) + 1 if previous else 1,
            "recovery_deadline_unix": deadline,
            "recovery_windows": previous.get("recovery_windows", 0) if previous else 0,
            "recovery_reason": previous.get("recovery_reason") if previous else None,
            "recovery_resumed_at_unix": previous.get("recovery_resumed_at_unix")
            if previous
            else None,
        }
        if self.independent:
            observation["slot_admissible"] = self._probe_admissible(gpu_uuid, probe)
            observation["slot_memory"] = self._slot_memory.get(gpu_uuid)
        observation["probe_id"] = content_hash(
            [
                gpu_uuid,
                self.boot_id,
                device["generation"],
                now,
                observation["probe_sequence"],
            ]
        )
        db.execute(
            "UPDATE devices SET observation=? WHERE uuid=?",
            (json.dumps(observation), gpu_uuid),
        )

    def _recovery_deadline(self, now: float) -> float:
        limits = self.executor.limits
        return (
            now
            + 2
            * (limits.probe_s + limits.close_grace_s + limits.stop_s + limits.command_s)
            + 30.0
        )

    def resume_device_recovery(self, gpu_uuid: str, *, reason: str) -> None:
        """After an explicit repair, reopen only the infrastructure probe budget.

        Never called on automatic restart. Keep the original owner, receipt,
        quarantine and rollout deadline; subsequent tick/refresh must prove recovery.
        """
        if not isinstance(reason, str) or not reason.strip():
            raise ValueError("a concrete repair reason is required")
        with self._operation(gpu_uuid), self._db() as db:
            device = db.execute(
                "SELECT * FROM devices WHERE uuid=?", (gpu_uuid,)
            ).fetchone()
            if device is None or device["admission"] != "quarantined":
                raise AdmissionBlocked("only a quarantined GPU has a recovery budget")
            if device["observation"] is None:
                self._record_probe(
                    db, gpu_uuid, GPUState(None, None, "recovery not yet observed")
                )
                device = db.execute(
                    "SELECT * FROM devices WHERE uuid=?", (gpu_uuid,)
                ).fetchone()
            observation = json.loads(device["observation"])
            now = self.wall_clock()
            if not math.isfinite(now):
                raise ValueError("finite resource recovery time required")
            observation.update(
                recovery_deadline_unix=self._recovery_deadline(now),
                recovery_windows=observation.get("recovery_windows", 0) + 1,
                recovery_reason=reason,
                recovery_resumed_at_unix=now,
            )
            db.execute(
                "UPDATE devices SET observation=? WHERE uuid=?",
                (json.dumps(observation), gpu_uuid),
            )
            self._reduce_device(db, gpu_uuid)

    @contextmanager
    def _operation(self, gpu_uuid: str) -> Iterator[None]:
        with self._policy_gate(), self._gpu_operation(gpu_uuid):
            yield

    @contextmanager
    def _gpu_operation(self, gpu_uuid: str) -> Iterator[None]:
        # File locks serialize side effects only. Their release does not free a
        # GPU: its outstanding owner lives durably in node.sqlite.
        if not isinstance(gpu_uuid, str) or not gpu_uuid.startswith("GPU-"):
            raise ValueError("physical GPU UUID required")
        path = self.root / (content_hash(gpu_uuid) + ".lock")
        fd = os.open(path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
        try:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                raise AdmissionBlocked("GPU operation already in progress") from exc
            with self._db(readonly=True) as db:
                self._assert_identity(db)
            yield
        finally:
            os.close(fd)

    def _load(self, owner: ExecutionOwner, *, retired: bool = False) -> dict:
        if (
            owner.node_id != self.node_id
            or (owner.boot_id != self.boot_id and not retired)
            or owner.policy_sha256 != self.executor.limits.sha256
        ):
            raise AdmissionBlocked("execution identity mismatch")
        with self._db(readonly=True) as db:
            row = db.execute(
                "SELECT * FROM executions WHERE binding=?", (owner.binding_sha256,)
            ).fetchone()
        if not row or json.loads(row["owner"]) != asdict(owner):
            raise AdmissionBlocked("unknown or replaced execution owner")
        return json.loads(row["record"])

    def _save(
        self,
        owner: ExecutionOwner,
        record: dict,
        *,
        launch: bool = False,
        probe: GPUState | None = None,
    ) -> None:
        with self._db() as db:
            if launch and not self._admission(db, owner.gpu_uuid)["allow_new"]:
                raise AdmissionBlocked("GPU is quarantined for resource cleanup")
            row = db.execute(
                "SELECT current,generation FROM devices WHERE uuid=?", (owner.gpu_uuid,)
            ).fetchone()
            if (
                not row
                or row["current"] != owner.binding_sha256
                or row["generation"] != owner.generation
            ):
                raise AdmissionBlocked(
                    "stale generation cannot modify device admission"
                )
            db.execute(
                "UPDATE executions SET record=? WHERE binding=?",
                (json.dumps(record, allow_nan=False), owner.binding_sha256),
            )
            if probe is not None:
                self._record_probe(db, owner.gpu_uuid, probe)
            self._reduce_device(db, owner.gpu_uuid)

    def _probe(self, gpu_uuid: str) -> GPUState:
        try:
            result = (self.executor.probe_shared(gpu_uuid)
                      if self.independent and self._shared_allowed(gpu_uuid)
                      else self.executor.probe(gpu_uuid))
            if not isinstance(result, GPUState):
                raise TypeError("typed GPU observation required")
            return result
        except Exception as exc:
            return GPUState(None, None, f"{type(exc).__name__}: {exc}")

    def _shared_allowed(self, gpu_uuid: str) -> bool:
        if not self.independent:
            return False
        if self.share_busy:
            return True
        peer = self._pair_peer(gpu_uuid)
        if (not peer or peer.get("slot_mode") != "independent_v1"
                or not peer.get("launch_requested") or peer.get("launch_closed")):
            return False
        # Protected GPUs can share only after this campaign admitted a new
        # independent owner on an actually empty GPU. Unknown clients never
        # grant this authority; no external process is signalled here.
        state = self.executor.inspect(ExecutionOwner.from_dict(peer["owner"]))
        return state.active and not state.stopped and not state.pending

    def _probe_admissible(self, gpu_uuid: str, probe: GPUState) -> bool:
        return probe.available or bool(
            self.independent and self._shared_allowed(gpu_uuid)
            and type(probe.clients_absent) is bool and probe.healthy is True
            and not probe.error
            and probe.source == "container_shared_functional_exit_passive"
        )

    def _slot_capacity(self, gpu_uuid: str, *, cached: bool = False) -> bool:
        if not self.independent:
            return True
        now = self.wall_clock()
        old = self._slot_memory.get(gpu_uuid)
        if cached and old and 0 <= now - old["observed_at"] < 10:
            return old["admissible"]
        try:
            budget = evaluate_slot_budget(**self.executor.gpu_memory(gpu_uuid))
            peer = self._pair_peer(gpu_uuid)
            if peer and not peer["launch_requested"] and not peer["launch_closed"]:
                # A prepared peer has not allocated VRAM yet; reserve both
                # peaks before starting either worker under the shared lock.
                budget["admissible"] = budget["admissible"] and (
                    budget["free_bytes"] >= 74 * 1024 ** 3
                )
            self._slot_memory[gpu_uuid] = {**budget, "observed_at": now}
            return budget["admissible"]
        except Exception as exc:
            self._slot_memory[gpu_uuid] = {
                "admissible": False, "observed_at": now,
                "error": f"{type(exc).__name__}: {exc}",
            }
            return False

    def _cleanup_receipt(self, owner, probe, stopped, empty, error=""):
        now = self.wall_clock()
        if (self.independent and not error and probe.healthy is True
                and not probe.error and type(probe.clients_absent) is bool
                and probe.source == "container_shared_functional_exit_passive"):
            return SlotCleanupReceipt(
                owner, now, True, stopped, empty, probe.clients_absent,
                probe.healthy, probe.error, slot=self.slot,
                slot_released=bool(stopped and empty), health_probe=asdict(probe),
                health_probe_observed_at=now,
            )
        return CleanupReceipt(owner, now, True, stopped, empty,
                              probe.clients_absent, probe.healthy, error or probe.error)

    def _pair_peer(self, gpu_uuid: str) -> dict | None:
        """Read the other slot while the shared physical GPU lock is held.

        Both slot databases use this directory's policy and UUID locks. The
        original slot-zero database and all existing owners remain unchanged.
        """
        path = self.root / ("node-slot-1.sqlite" if self.slot == 0 else "node.sqlite")
        if not path.exists():
            return None
        if path.is_symlink():
            raise AdmissionBlocked("peer slot database must not be a symlink")
        db = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)
        try:
            db.row_factory = sqlite3.Row
            self._assert_identity(db)
            row = db.execute(
                "SELECT e.owner,e.record FROM devices d JOIN executions e "
                "ON e.binding=d.current WHERE d.uuid=?", (gpu_uuid,),
            ).fetchone()
        finally:
            db.close()
        return ({"owner": json.loads(row["owner"]), **json.loads(row["record"])}
                if row else None)

    @staticmethod
    def _pair_released(peer: dict | None) -> bool:
        return peer is None or bool(
            peer.get("receipt") and CleanupReceipt.from_dict(peer["receipt"]).verified
        )

    def _pair_prepare_wave(self, gpu_uuid: str, binding: ExecutionBinding) -> str:
        peer = self._pair_peer(gpu_uuid)
        if self._pair_released(peer):
            return content_hash([self.boot_id, gpu_uuid, binding.sha256])
        if (peer and peer.get("pair_wave") and not peer["launch_requested"]
                and not peer["launch_closed"]):
            return peer["pair_wave"]
        raise PairAdmissionWaiting("wait for both physical GPU slot owners to finish")

    def pair_prepare_ready(self, gpu_uuid: str) -> bool:
        """Read-only scheduling hint; prepare rechecks under the physical GPU lock."""
        if not self.paired:
            return True
        if self.independent:
            peer = self._pair_peer(gpu_uuid)
            if not self._shared_allowed(gpu_uuid) and not self._pair_released(peer):
                return False
            # Queue selection must remain nonblocking. Actual memory and GPU
            # health are rechecked in asynchronous prepare/launch under the
            # physical GPU lock; stale hints never grant a launch.
            memory = self._slot_memory.get(gpu_uuid)
            return not (memory and 0 <= self.wall_clock() - memory["observed_at"] < 10
                        and not memory["admissible"])
        peer = self._pair_peer(gpu_uuid)
        return self._pair_released(peer) or bool(
            peer and peer.get("pair_wave") and not peer["launch_requested"]
            and not peer["launch_closed"]
        )

    def _pair_launch_members(self, owner: ExecutionOwner, record: dict) -> list[str]:
        peer = self._pair_peer(owner.gpu_uuid)
        if (peer and peer.get("pair_wave") == record["pair_wave"]
                and (peer["launch_requested"] or not peer["launch_closed"])):
            members = sorted([owner.binding_sha256, peer["owner"]["binding_sha256"]])
            if peer["launch_requested"]:
                if peer.get("pair_members") != members:
                    raise AdmissionBlocked("peer launched outside this prepared pair")
            elif not self._probe(owner.gpu_uuid).available:
                raise AdmissionBlocked("physical GPU changed before paired launch")
            return members
        # An odd final group must not be left waiting forever for a second
        # pending group. Seal a single-member wave only on a fresh empty GPU;
        # no later worker may join it while it is running.
        if (not self._pair_released(peer)
                or self.clock() - record["pair_prepared_at"] < 30.0
                or not self._probe(owner.gpu_uuid).available):
            raise AdmissionBlocked("waiting for the second prepared slot or an empty GPU")
        return [owner.binding_sha256]

    def _pair_waits_for_peer(self, owner: ExecutionOwner, record: dict) -> bool:
        peer = self._pair_peer(owner.gpu_uuid)
        if not peer or peer.get("pair_wave") != record.get("pair_wave"):
            return False
        if not peer["launch_requested"]:
            return False
        peer_owner = ExecutionOwner.from_dict(peer["owner"])
        state = self.executor.inspect(peer_owner)
        return not (state.stopped and state.descendants_empty and not state.pending)

    def prepare(self, binding: ExecutionBinding, gpu_uuid: str) -> ExecutionOwner:
        """Fresh admission always probes; util=0 or a previous receipt is insufficient."""
        with self._operation(gpu_uuid):
            with self._db(readonly=True) as db:
                previous = db.execute(
                    "SELECT owner FROM executions WHERE binding=?", (binding.sha256,)
                ).fetchone()
                device = db.execute(
                    "SELECT * FROM devices WHERE uuid=?", (gpu_uuid,)
                ).fetchone()
            if previous:
                owner = ExecutionOwner.from_dict(json.loads(previous["owner"]))
                if owner.policy_sha256 != self.executor.limits.sha256:
                    raise AdmissionBlocked(
                        "historical execution belongs to a retired policy"
                    )
                if owner.gpu_uuid != gpu_uuid:
                    raise AdmissionBlocked("original attempt cannot move GPUs")
                return owner
            if device and device["admission"] not in {"available", "boot_recheck"}:
                raise AdmissionBlocked("GPU has an outstanding owner or is quarantined")
            if not self._slot_capacity(gpu_uuid):
                raise PairAdmissionWaiting("waiting for independent slot VRAM reservation")
            wave = (self._pair_prepare_wave(gpu_uuid, binding)
                    if self.paired and not self.independent else None)
            probe = self._probe(gpu_uuid)
            if not self._probe_admissible(gpu_uuid, probe):
                with self._db() as db:
                    db.execute(
                        "INSERT INTO devices (uuid,generation,admission,current) "
                        "VALUES (?,0,'quarantined',NULL) ON CONFLICT(uuid) DO NOTHING",
                        (gpu_uuid,),
                    )
                    self._record_probe(db, gpu_uuid, probe)
                    self._reduce_device(db, gpu_uuid)
                raise AdmissionBlocked(
                    "device admission probe is not empty and healthy"
                )
            generation = device["generation"] + 1 if device else 1
            owner = ExecutionOwner(
                binding.sha256,
                self.node_id,
                self.boot_id,
                gpu_uuid,
                generation,
                f"robotactile-{content_hash([self.boot_id, gpu_uuid, generation, binding.sha256])}.service",
                self.executor.limits.sha256,
            )
            now = self.clock()
            if not math.isfinite(now):
                raise ValueError("finite monotonic time required")
            record = {
                "binding": asdict(binding),
                "launch_requested": False,
                "launch_closed": False,
                "invocation_id": None,
                "unit_state": None,
                "unit_observed_at_unix": None,
                "recipe_sha256": None,
                "runtime_deadline": now + self.executor.limits.runtime_s,
                "progress_at": now,
                "progress_origin": "launch_v1",
                "sequence": -1,
                "stage": "prepared",
                "closing_at": None,
                "resource_close_sequence": None,
                "resource_close_deadline": None,
                "close_requested": False,
                "stop_requested": False,
                "reason": "",
                "receipt": None,
            }
            if wave is not None:
                record.update(slot=self.slot, pair_wave=wave, pair_prepared_at=now)
            if self.independent:
                record.update(slot=self.slot, slot_mode="independent_v1")
            with self._db() as db:
                db.execute(
                    "INSERT INTO executions VALUES (?,?,?)",
                    (binding.sha256, json.dumps(asdict(owner)), json.dumps(record)),
                )
                db.execute(
                    "INSERT INTO devices (uuid,generation,admission,current) VALUES (?,?,'reserved',?) "
                    "ON CONFLICT(uuid) DO UPDATE SET generation=excluded.generation, "
                    "admission='reserved',current=excluded.current",
                    (gpu_uuid, generation, binding.sha256),
                )
                self._record_probe(db, gpu_uuid, probe)
                self._reduce_device(db, gpu_uuid)
            return owner

    def reconcile_device(self, gpu_uuid: str) -> bool:
        """Drive the original physical owner before admitting another campaign.

        Tick retains the owner's original deadlines and cleanup budget. It does
        not relaunch a worker or change any scientific ledger, and an active
        owner still inside its budget continues to hold the device.
        """
        with self._db(readonly=True) as db:
            row = db.execute(
                "SELECT owner FROM executions WHERE binding=(SELECT current FROM devices WHERE uuid=?)",
                (gpu_uuid,),
            ).fetchone()
        if row is not None:
            owner = ExecutionOwner.from_dict(json.loads(row["owner"]))
            receipt = self.tick(owner, recheck=True)
            if receipt is None or not receipt.verified:
                return False
        return self.refresh_device(gpu_uuid)

    def refresh_device(self, gpu_uuid: str) -> bool:
        """Passive health recheck; never bypass an unresolved execution receipt.

        Recovery deadlines bound active cleanup, not how long an empty healthy
        device stays quarantined. A passive probe can reopen a recovered device
        after that deadline without renewing any execution or recovery budget.
        """
        with self._operation(gpu_uuid):
            with self._db(readonly=True) as db:
                row = db.execute(
                    "SELECT * FROM devices WHERE uuid=?", (gpu_uuid,)
                ).fetchone()
                execution = (
                    db.execute(
                        "SELECT owner,record FROM executions WHERE binding=?",
                        (row["current"],),
                    ).fetchone()
                    if row and row["current"]
                    else None
                )
            if execution:
                record = json.loads(execution["record"])
                raw = record["receipt"]
                if raw is None:
                    raise AdmissionBlocked("reconcile the original execution first")
                receipt = CleanupReceipt.from_dict(raw)
                if not receipt.verified:
                    if not receipt.lifecycle_verified:
                        raise AdmissionBlocked("reconcile the original execution first")
                    receipt = self._refresh_stopped_receipt(receipt.owner, record)
                    return receipt.verified and receipt.gpu_healthy is True
            probe = self._probe(gpu_uuid)
            with self._db() as db:
                db.execute(
                    "INSERT INTO devices (uuid,generation,admission,current) "
                    "VALUES (?,0,'quarantined',NULL) ON CONFLICT(uuid) DO NOTHING",
                    (gpu_uuid,),
                )
                self._record_probe(db, gpu_uuid, probe)
                self._reduce_device(db, gpu_uuid)
            return self._probe_admissible(gpu_uuid, probe)

    def _refresh_stopped_receipt(self, owner: ExecutionOwner, record: dict) -> CleanupReceipt:
        """Refresh only GPU facts after irreversible process-tree reclamation.

        Active cleanup remains budgeted. A stopped original owner cannot launch
        again, so observing changing external GPU clients needs no cleanup-budget
        reset, new generation, process signal or rollout retry.
        """
        previous = CleanupReceipt.from_dict(record["receipt"])
        if not previous.lifecycle_verified or previous.owner != owner:
            raise AdmissionBlocked("original process-tree cleanup is unconfirmed")
        if record["launch_requested"] and owner.boot_id == self.boot_id:
            try:
                state = self._inspect(owner, record)
            except Exception as exc:
                return self._finish(owner, record, None, f"observation_unknown: {exc}")
            if not (state.stopped and state.descendants_empty and not state.pending):
                return self._finish(owner, record, None, "original lifecycle is unconfirmed")
        elif owner.boot_id != self.boot_id and record.get("retired_boot") != self.boot_id:
            raise AdmissionBlocked("old boot was not explicitly retired")
        probe = self._probe(owner.gpu_uuid)
        receipt = self._cleanup_receipt(owner, probe, True, True)
        record["receipt"] = asdict(receipt)
        self._save(owner, record, probe=probe)
        return receipt

    def _record_unit_state(self, record: dict, state: UnitState) -> UnitState:
        """Keep the last identity-checked OS observation, not a success verdict."""
        if not isinstance(state, UnitState):
            raise AdmissionBlocked("typed unit observation required")
        if record["invocation_id"] not in (None, state.invocation_id):
            raise AdmissionBlocked(
                "unit invocation changed; original lifecycle unknown"
            )
        record["invocation_id"] = state.invocation_id
        record["unit_state"] = asdict(state)
        record["unit_observed_at_unix"] = self.wall_clock()
        return state

    def _inspect(self, owner: ExecutionOwner, record: dict) -> UnitState:
        return self._record_unit_state(record, self.executor.inspect(owner))

    def launch(self, owner: ExecutionOwner, recipe: Recipe) -> None:
        """The launch intent is consumed once, including when its acknowledgement is lost."""
        with self._operation(owner.gpu_uuid):
            record = self._load(owner)
            if record["launch_closed"] or self.clock() >= record["runtime_deadline"]:
                raise AdmissionBlocked("launch generation is closed or expired")
            digest = content_hash(asdict(recipe))
            if record["recipe_sha256"] not in (None, digest):
                raise AdmissionBlocked("original execution recipe cannot change")
            if record["launch_requested"]:
                # No second start even if the first call returned an exception.
                return
            if self.independent:
                if not self._slot_capacity(owner.gpu_uuid):
                    raise PairAdmissionWaiting("waiting for independent slot VRAM reservation")
                probe = self._probe(owner.gpu_uuid)
                if not self._probe_admissible(owner.gpu_uuid, probe):
                    raise PairAdmissionWaiting("independent slot resource observation unavailable")
                record["slot_mode"] = "independent_v1"
            elif record.get("pair_wave"):
                record["pair_members"] = self._pair_launch_members(owner, record)
            record.update(
                launch_requested=True, recipe_sha256=digest, stage="launching"
            )
            # Only newly prepared records opt in. Persist the launch-boundary
            # origin with the one-shot intent, before executor side effects;
            # acknowledgement latency, retries and recovery never renew it.
            # Legacy records retain their original prepare-based deadline.
            if record.get("progress_origin") == "launch_v1":
                record["progress_at"] = self.clock()
            self._save(owner, record, launch=True)
            try:
                remaining = record["runtime_deadline"] - self.clock()
                if remaining <= 0:
                    raise AdmissionBlocked("launch budget elapsed before dispatch")
                state = self.executor.start(
                    owner, recipe, remaining_runtime_s=remaining
                )
                self._record_unit_state(record, state)
                record["stage"] = "running"
                self._save(owner, record)
            except Exception as exc:
                self._finish(owner, record, None, f"launch_unknown: {exc}")
                raise AdmissionBlocked(
                    "launch uncertain; only original-owner recheck allowed"
                ) from exc

    def progress(
        self,
        owner: ExecutionOwner,
        sequence: int,
        stage: str,
        *,
        resource_close_sequence: int | None = None,
    ) -> None:
        """Record advancing stage progress, not a heartbeat; absolute limits never move."""
        if (
            type(sequence) is not int
            or sequence < 0
            or not isinstance(stage, str)
            or not stage
        ):
            raise ValueError("monotonic progress sequence and stage required")
        if stage == "resource_close_started" and resource_close_sequence is None:
            resource_close_sequence = sequence
        if resource_close_sequence is not None and (
            type(resource_close_sequence) is not int
            or not 0 <= resource_close_sequence <= sequence
        ):
            raise ValueError("invalid resource close sequence")
        with self._operation(owner.gpu_uuid):
            record = self._load(owner)
            if record["launch_closed"] or not record["launch_requested"]:
                raise AdmissionBlocked("execution is not open for progress")
            if sequence <= record["sequence"]:
                raise AdmissionBlocked("duplicate or stale progress")
            now = self.clock()
            if now >= min(
                record["runtime_deadline"],
                record["progress_at"] + self.executor.limits.progress_s,
            ):
                raise AdmissionBlocked("execution deadline already elapsed")
            record.update(sequence=sequence, stage=stage, progress_at=now)
            # The latest worker snapshot carries its active close token, so a
            # fast finish/next condition cannot leave a stale close window.
            # Persist the first controller-observed deadline; repeats never renew it.
            if resource_close_sequence is None:
                record["resource_close_deadline"] = None
            elif resource_close_sequence != record.get("resource_close_sequence"):
                record["resource_close_deadline"] = (
                    now + self.executor.limits.close_grace_s
                )
            record["resource_close_sequence"] = resource_close_sequence
            self._save(owner, record)

    def _close(self, owner: ExecutionOwner, record: dict, reason: str) -> None:
        if record["closing_at"] is None:
            record.update(launch_closed=True, closing_at=self.clock(), reason=reason)
            health = self.supervision_health.get(owner.gpu_uuid)
            if health and health.get("owner_sha256") == owner.sha256:
                record["supervision_health"] = dict(health)
            self._save(owner, record)
        if record["launch_requested"] and not record["close_requested"]:
            # Persist first. A crash in this window may skip TERM, but cannot
            # issue an unbounded sequence of requests or extend the deadline.
            record["close_requested"] = True
            self._save(owner, record)
            self.executor.request_close(owner)

    def begin_cleanup(
        self, owner: ExecutionOwner, *, reason: str = "controller_stop"
    ) -> None:
        with self._operation(owner.gpu_uuid):
            record = self._load(owner)
            if record["receipt"]:
                return
            try:
                if record["launch_requested"]:
                    self._inspect(owner, record)
                self._close(owner, record, reason)
            except Exception as exc:
                self._finish(owner, record, None, f"close_unknown: {exc}")

    def _finish(
        self,
        owner: ExecutionOwner,
        record: dict,
        state: UnitState | None,
        error: str = "",
    ) -> CleanupReceipt | None:
        # Persist the launch tombstone before probing/releasing. Missing unit
        # evidence is never upgraded to an empty lifecycle. A never-issued
        # launch has independent proof from this intent, serialized by UUID.
        health = self.supervision_health.get(owner.gpu_uuid)
        if error and health and health.get("owner_sha256") == owner.sha256:
            record.setdefault("supervision_health", dict(health))
        record["launch_closed"] = True
        self._save(owner, record)
        if not self.independent and record.get("pair_wave") and self._pair_waits_for_peer(owner, record):
            # The first finished worker cannot assert that the physical GPU is
            # empty while its admitted sibling is running. Do not probe, signal
            # the sibling, renew deadlines, or mint a successful receipt here.
            return None
        stopped = not record["launch_requested"] or bool(
            state and state.stopped and not state.pending
        )
        empty = not record["launch_requested"] or bool(
            state and state.descendants_empty
        )
        probe = (
            self._probe(owner.gpu_uuid)
            if stopped and empty and not error
            else GPUState(None, None)
        )
        receipt = self._cleanup_receipt(owner, probe, stopped, empty, error)
        record["receipt"] = asdict(receipt)
        self._save(owner, record, probe=probe)
        return receipt

    def tick(
        self, owner: ExecutionOwner, *, recheck: bool = False, launched_only: bool = False
    ) -> CleanupReceipt | None:
        """One bounded poll. Unknown terminal receipts are stable until explicit recheck."""
        with self._operation(owner.gpu_uuid):
            record = self._load(owner, retired=True)
            if launched_only and not record["launch_requested"]:
                return None
            if record["receipt"]:
                old = CleanupReceipt.from_dict(record["receipt"])
                if old.verified or not recheck:
                    return old
                if owner.gpu_uuid in self.admission()["recovery_exhausted_gpu_uuids"]:
                    if old.lifecycle_verified:
                        return self._refresh_stopped_receipt(owner, record)
                    return old
                # Recheck only the original owner. Never restart, erase failure
                # identity or create a new budget while recovering.
                record["receipt"] = None
            if owner.boot_id != self.boot_id:
                if record.get("retired_boot") != self.boot_id:
                    raise AdmissionBlocked("old boot was not explicitly retired")
                # A changed boot on the enrolled physical host retires old OS
                # processes/units, but NOT GPU health or new foreign clients.
                # Never inspect/signal an old unit name in the new boot.
                self._save(owner, record)
                probe = self._probe(owner.gpu_uuid)
                receipt = CleanupReceipt(
                    owner,
                    self.wall_clock(),
                    True,
                    True,
                    True,
                    probe.clients_absent,
                    probe.healthy,
                    probe.error,
                )
                record["receipt"] = asdict(receipt)
                self._save(owner, record, probe=probe)
                return receipt
            try:
                if not record["launch_requested"]:
                    if (
                        record["launch_closed"]
                        or self.clock() >= record["runtime_deadline"]
                    ):
                        return self._finish(owner, record, None)
                    return None
                state = self._inspect(owner, record)
                self._save(owner, record)
                if state.stopped and state.descendants_empty and not state.pending:
                    return self._finish(owner, record, state)
                now = self.clock()
                reason = (
                    "runtime_deadline"
                    if now >= record["runtime_deadline"]
                    else "resource_close_deadline"
                    if record.get("resource_close_deadline") is not None
                    and now >= record["resource_close_deadline"]
                    else "progress_deadline"
                    if now >= record["progress_at"] + self.executor.limits.progress_s
                    else ""
                )
                if record["launch_closed"] or reason:
                    self._close(
                        owner, record, record["reason"] or reason or "reconcile_unknown"
                    )
                    stop_at = record["closing_at"] + self.executor.limits.close_grace_s
                    if now >= stop_at and not record["stop_requested"]:
                        record["stop_requested"] = True
                        self._save(owner, record)
                        self.executor.stop(owner)
                    if now >= stop_at + self.executor.limits.stop_s:
                        return self._finish(
                            owner, record, None, "cleanup_deadline_unconfirmed"
                        )
                return None
            except Exception as exc:
                return self._finish(owner, record, None, f"observation_unknown: {exc}")

    def recover(self) -> dict[str, CleanupReceipt | None]:
        """Poll persisted owners on restart; never invent a replacement attempt.

        Replay saved receipts, including those not yet delivered to the ledger.
        None means the caller must tick that owner; this read-only inbox never
        serializes blocking OS probes across all GPUs. A service must drive the
        per-GPU ticks independently. It does not discover unmanaged services or
        install a watchdog; those remain deployment qualification requirements.
        """
        with self._db(readonly=True) as db:
            rows = db.execute("SELECT owner,record FROM executions").fetchall()
        outcomes = {}
        for row in rows:
            record = json.loads(row["record"])
            owner = ExecutionOwner.from_dict(json.loads(row["owner"]))
            outcomes[owner.sha256] = (
                CleanupReceipt.from_dict(record["receipt"])
                if record["receipt"]
                else None
            )
        return outcomes

    def execution(self, owner: ExecutionOwner, binding: ExecutionBinding | None = None) -> dict:
        """Read one current owner without decoding unrelated historical records."""
        with self._db(readonly=True) as db:
            self._assert_identity(db)
            row = db.execute(
                "SELECT e.owner,e.record,d.generation FROM executions e "
                "JOIN devices d ON d.current=e.binding WHERE e.binding=? AND d.uuid=?",
                (owner.binding_sha256, owner.gpu_uuid),
            ).fetchone()
            if (not row or json.loads(row["owner"]) != asdict(owner)
                    or row["generation"] != owner.generation
                    or owner.node_id != self.node_id or owner.boot_id != self.boot_id
                    or owner.policy_sha256 != self.executor.limits.sha256):
                raise AdmissionBlocked("unknown, retired or replaced execution owner")
            record = json.loads(row["record"])
            if binding is not None and (binding.sha256 != owner.binding_sha256
                                       or record["binding"] != asdict(binding)):
                raise AdmissionBlocked("execution differs from original binding")
            return {"owner": json.loads(row["owner"]), **record}

    def snapshot(self, *, active_only: bool = False, bindings: tuple[str, ...] | None = None) -> dict:
        """Observed infrastructure facts, never scientific or accepted counts."""
        with self._db(readonly=True) as db:
            devices = [
                {
                    **dict(row),
                    "slot": self.slot,
                    "observation": json.loads(row["observation"])
                    if row["observation"]
                    else None,
                }
                for row in db.execute("SELECT * FROM devices ORDER BY uuid")
            ]
            query = "SELECT * FROM executions"
            selected: set[str] = set(bindings or ())
            if active_only:
                selected.update(row["current"] for row in devices if row["current"])
            if active_only or bindings is not None:
                # Indexed lookups avoid both a history scan and SQLite's variable limit.
                rows = (db.execute(query + " WHERE binding=?", (key,)).fetchone()
                        for key in sorted(selected))
            else:
                rows = db.execute(query + " ORDER BY binding")
            executions = [
                {"owner": json.loads(row["owner"]), **json.loads(row["record"])}
                for row in rows if row is not None
            ]
            admission = self._admission(db)
        return {
            "node_id": self.node_id,
            "slot": self.slot,
            "boot_id": self.boot_id,
            "machine_id": self.machine_id,
            "devices": devices,
            "executions": executions,
            "admission": admission,
        }
