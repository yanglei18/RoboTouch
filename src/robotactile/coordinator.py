"""One local Ledger writer and a small authenticated node boundary.

Only unclaimed groups are placed dynamically. Claims, bindings and accepted
results use the existing Ledger; explicit recovery policy may admit published,
healthy cleaned failures. The coordinator never releases a GPU or expires an owner.
HTTP is loopback-only: remote nodes use an SSH tunnel, not a public plaintext
control port. The same QueueLedger facade works in-process and over that tunnel.
"""

from __future__ import annotations

import gzip
import hmac
import json
import math
import os
import re
import threading
import time
import urllib.error
import urllib.request
import zlib
from concurrent.futures import Future, ThreadPoolExecutor, wait
from copy import deepcopy
from dataclasses import asdict, is_dataclass
from enum import Enum
from http.client import HTTPException
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

from robotactile.artifacts import (
    _json_regular,
    _json_unchanged,
    _unique,
    read_json,
    read_queue_document,
    write_json,
)
from robotactile.continuation import AcceptedIndex
from robotactile.controller_status import completion_state, terminal_ready
from robotactile.ledger import LeaseConflict, Ledger
from robotactile.linux_executor import Limits
from robotactile.protocol import FrozenProtocol, GroupKey, content_hash
from robotactile.results import (
    CleanupReceipt,
    ConditionResult,
    ExecutionBinding,
    ExecutionOwner,
    Failure,
    FailureKind,
    SlotCleanupReceipt,
)
from robotactile.retry import QueueRecoveryPolicy, RetryPolicy

SCHEMA = "robotactile.queue-plan.v1"
_MAX_BYTES = 4 * 1024 * 1024
_STATE_WRITES = frozenset(
    {
        "claim",
        "bind_execution",
        "queue_publication",
        "publication_error",
        "publication_retry",
        "record_publication",
        "reconcile",
        "revoke_unlaunched",
    }
)
_METHODS = frozenset(
    {
        "bind_execution",
        "execution_owner",
        "require_publication",
        "queue_publication",
        "publication_error",
        "publication_retry",
        "record_publication",
        "reconcile",
        "record_progress",
        "heartbeat",
        "revoke_unlaunched",
    }
)
_TYPES = {
    c.__name__: c
    for c in (
        ExecutionBinding,
        ExecutionOwner,
        CleanupReceipt,
        SlotCleanupReceipt,
        ConditionResult,
        Failure,
        RetryPolicy,
        GroupKey,
    )
}


def validate_queue(plan: dict):
    """Pure declaration validation; no DB, sockets, imports of model factories."""
    declaration = Coordinator.__new__(Coordinator)
    declaration.plan = plan
    declaration._validate()


def _verified_terminal_stop(report: dict | None, attempts: list[dict]) -> bool:
    """Retained stop evidence, not a claim about a currently reachable process."""
    if not report:
        return False
    controller = report.get("controller", {})
    if (
        controller.get("state") != "stopped"
        or controller.get("terminal_verified") is False
        or not terminal_ready(report)
    ):
        return False
    expected = {a["id"]: a for a in attempts}
    recorded = {a.get("attempt_id"): a for a in report.get("attempts", [])}
    if set(recorded) != set(expected) or len(recorded) != len(
        report.get("attempts", [])
    ):
        return False
    return not any(
        recorded[key].get("binding_sha256") != a["binding"].sha256
        or recorded[key].get("state") != a["state"]
        for key, a in expected.items()
    )


def _encode(value):
    if isinstance(value, Enum):
        return value.value
    if is_dataclass(value):
        return {"_type": type(value).__name__, "value": _encode(asdict(value))}
    if isinstance(value, Path):
        return {"_type": "Path", "value": str(value)}
    if isinstance(value, (tuple, frozenset)):
        return {"_type": type(value).__name__, "value": [_encode(v) for v in value]}
    if isinstance(value, list):
        return [_encode(v) for v in value]
    if isinstance(value, dict):
        return {k: _encode(v) for k, v in value.items()}
    return value


def _decode(value):
    if isinstance(value, list):
        return [_decode(v) for v in value]
    if not isinstance(value, dict):
        return value
    if "_type" not in value:
        return {k: _decode(v) for k, v in value.items()}
    kind, raw = value["_type"], _decode(value["value"])
    if kind == "Path":
        return Path(raw)
    if kind in {"tuple", "frozenset"}:
        return tuple(raw) if kind == "tuple" else frozenset(raw)
    cls = _TYPES[kind]
    if cls is RetryPolicy:
        return cls(**{**raw, "retryable_codes": frozenset(raw["retryable_codes"])})
    return cls.from_dict(raw) if hasattr(cls, "from_dict") else cls(**raw)


class Coordinator:
    """Serialize all protocol facades on a node-local DB; no second state machine."""

    def __init__(
        self,
        root: Path,
        plan: dict,
        *,
        historical_sources=(),
        recovery_policy: QueueRecoveryPolicy | None = None,
        recovery_authorizations: dict[str, str] | None = None,
        execution_profiles: dict | None = None,
        deployment_fleet: dict | None = None,
    ):
        import fcntl

        from robotactile.controller import _private

        self.root, self.plan = Path(root), plan
        from robotactile.execution_topology import (
            effective_execution_plan, load_execution_topology,
        )

        self.execution_topology = load_execution_topology(plan)
        self.execution_plan = effective_execution_plan(plan, self.execution_topology)
        self.topology_sha256 = (
            content_hash(self.execution_topology) if self.execution_topology else None
        )
        from robotactile.lane_policy import load_lane_policy

        self.lane_policy = load_lane_policy(plan, execution_plan=self.execution_plan)
        if (self.root / "writer-migrated.json").exists():
            raise ValueError("central writer migrated; this state is a read-only archive")
        recovery_path = self.root / "recovery_config.json"
        stored_recovery = read_json(recovery_path) if recovery_path.exists() else None
        explicit_recovery = any(
            value is not None
            for value in (recovery_policy, recovery_authorizations, execution_profiles)
        )
        if stored_recovery:
            # Older immutable files predate this opt-in. Normalize only the
            # in-memory comparison; absence never authorizes interruptions and
            # resuming the default must not rewrite historical configuration.
            stored_recovery["policy"].setdefault(
                "allow_authorized_operator_interruptions", False
            )
            if recovery_policy is None:
                raw_policy = stored_recovery["policy"]
                recovery_policy = QueueRecoveryPolicy(
                    **{
                        **raw_policy,
                        "retryable_codes": frozenset(raw_policy["retryable_codes"]),
                    }
                )
            if recovery_authorizations is None:
                recovery_authorizations = stored_recovery["authorizations"]
            if execution_profiles is None:
                execution_profiles = stored_recovery["profiles"]
        self.recovery_policy = recovery_policy or QueueRecoveryPolicy()
        if not isinstance(self.recovery_policy, QueueRecoveryPolicy):
            raise ValueError("typed queue recovery policy required")
        self.recovery_authorizations = dict(recovery_authorizations or {})
        self.execution_profiles = json.loads(json.dumps(execution_profiles or {}))
        if any(
            not isinstance(attempt, str)
            or not attempt.strip()
            or not isinstance(code, str)
            or re.fullmatch(r"[a-z][a-z0-9_]*", code) is None
            for attempt, code in self.recovery_authorizations.items()
        ):
            raise ValueError(
                "exact attempt IDs mapped to stable failure codes required"
            )
        _private(self.root)
        self.lock = threading.RLock()
        self._fd = os.open(
            self.root / "coordinator.lock", os.O_CREAT | os.O_RDWR, 0o600
        )
        self.ledgers = {}
        try:
            fcntl.flock(self._fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            self._validate()
            self.active_nodes = frozenset(self.nodes)
            self.fleet_sha256 = None
            if deployment_fleet is not None:
                from robotactile.fleet import validate_fleet

                validate_fleet(deployment_fleet)
                if deployment_fleet.get("queue") != self.plan:
                    raise ValueError("deployment fleet must retain the original queue")
                self.active_nodes = frozenset(
                    node["plan"]["node_id"] for node in deployment_fleet["nodes"]
                )
                self.fleet_sha256 = content_hash(deployment_fleet)
            self._validate_execution_profiles()
            if self.execution_topology is not None:
                topology_root = self.root / "execution_topology_history"
                _private(topology_root)
                topology_path = topology_root / (self.topology_sha256 + ".json")
                if topology_path.exists():
                    if read_json(topology_path) != self.execution_topology:
                        raise ValueError("execution topology history differs from its hash")
                else:
                    write_json(topology_path, self.execution_topology)
            if "scheduling_transfer" in plan:
                from robotactile.scheduling_transfer import (
                    verify_execution_upgrade,
                    verify_transfer,
                )

                verify_transfer(plan, target_state=self.root)
                verify_execution_upgrade(plan, self.root, self.execution_profiles)
            recovery_config = {
                "queue_sha256": content_hash(plan),
                "policy": {
                    **asdict(self.recovery_policy),
                    "retryable_codes": sorted(self.recovery_policy.retryable_codes),
                },
                "authorizations": self.recovery_authorizations,
                "profiles": self.execution_profiles,
            }
            profile_upgrade = (
                stored_recovery is not None and stored_recovery != recovery_config
            )
            if profile_upgrade and {
                key: value
                for key, value in stored_recovery.items()
                if key != "profiles"
            } != {
                key: value
                for key, value in recovery_config.items()
                if key != "profiles"
            }:
                raise ValueError(
                    "queue, recovery policy and authorizations configuration is immutable"
                )
            from robotactile.planning import cohort_progress

            self._cohort_baseline = cohort_progress(
                plan, [], sources=historical_sources
            )
            path = self.root / "plan.json"
            if path.exists():
                if read_queue_document(path) != plan:
                    raise ValueError(
                        "queue plan is immutable; use its original identity"
                    )
            else:
                write_json(path, plan)
            if profile_upgrade:
                history_root = self.root / "recovery_config_history"
                _private(history_root)
                history_path = history_root / (content_hash(stored_recovery) + ".json")
                if history_path.exists():
                    if read_json(history_path) != stored_recovery:
                        raise ValueError(
                            "recovery configuration history differs from its hash"
                        )
                else:
                    write_json(history_path, stored_recovery)
                # Archive durably before atomic replacement. A crash between
                # these steps leaves the old current config and a reusable
                # immutable archive; claimed allocation documents are untouched.
                write_json(recovery_path, recovery_config, replace=True)
            elif explicit_recovery and stored_recovery is None:
                write_json(recovery_path, recovery_config)
            for identity, context in self.contexts.items():
                self.ledgers[identity] = Ledger(
                    self.root / "ledger.sqlite", context["protocol"]
                )
            db = next(iter(self.ledgers.values())).db
            with db:
                db.execute(
                    "CREATE TABLE IF NOT EXISTS queue_allocations ("
                    "attempt_id TEXT PRIMARY KEY REFERENCES attempts(id), document TEXT NOT NULL)"
                )
                db.execute(
                    "CREATE TABLE IF NOT EXISTS node_snapshots (node_id TEXT PRIMARY KEY, document TEXT NOT NULL)"
                )
                db.execute(
                    "CREATE TABLE IF NOT EXISTS queue_enrollment (node_id TEXT PRIMARY KEY, document TEXT NOT NULL)"
                )
                from robotactile.scheduling_transfer import initialize

                initialize(db)
        except BaseException:
            self.close()
            raise

    def _validate(self):
        from robotactile.controller import Job, validate_execution_config

        if self.plan.get("schema") != SCHEMA or not self.plan.get("groups"):
            raise ValueError("explicit nonempty queue-plan required")
        self.contexts, self.groups, self.excluded = {}, {}, set()
        execution_plan = getattr(self, "execution_plan", self.plan)
        self.nodes = execution_plan["nodes"]
        for raw in execution_plan["contexts"]:
            protocol = FrozenProtocol.from_dict(raw["protocol"])
            if protocol.sha256 in self.contexts:
                raise ValueError("duplicate protocol context")
            self.contexts[protocol.sha256] = {**raw, "protocol": protocol}
            descriptor = raw.get("historical_accepted")
            if descriptor is not None:
                index = AcceptedIndex.from_dict(
                    descriptor["index"], expected_sha256=descriptor["sha256"]
                )
                self.excluded.update(
                    set(protocol.group_keys())
                    - set(index.pending(protocol.group_keys()))
                )
        attempts, lanes = set(), set()
        for node_id, node in self.nodes.items():
            validate_execution_config(node)
            if node_id != node["node_id"] or not node["lanes"]:
                raise ValueError("node identity and explicit lanes required")
            from robotactile.artifacts import StorageBudget

            Limits(**node["limits"])
            StorageBudget(**node["storage_budget"])
            RetryPolicy(
                **{
                    **node["retry"],
                    "retryable_codes": frozenset(node["retry"]["retryable_codes"]),
                }
            )
            if not 0 < node["poll_s"] <= 5 or any(
                isinstance(node[field], bool)
                or not isinstance(node[field], int)
                or node[field] <= 0
                for field in ("max_files", "max_bytes")
            ):
                raise ValueError("positive quotas and bounded poll interval required")
            indices = set()
            for lane in node["lanes"]:
                if lane["gpu_uuid"] in lanes or lane["gpu"] in indices:
                    raise ValueError(
                        "GPU UUID and local lane must have one physical owner"
                    )
                lanes.add(lane["gpu_uuid"])
                indices.add(lane["gpu"])
        for row in self.plan["groups"]:
            key = GroupKey(**row["key"])
            if key in self.groups or row["attempt_id"] in attempts:
                raise ValueError("queue groups and attempt identities must be unique")
            if (
                key not in self.contexts[key.protocol_sha256]["protocol"].group_keys()
                or key in self.excluded
            ):
                raise ValueError("foreign or historical accepted queue group")
            self.groups[key] = row
            attempts.add(row["attempt_id"])
            eligible = self.contexts[key.protocol_sha256]["profiles"]
            if not eligible or set(eligible) - self.nodes.keys():
                raise ValueError("explicit compatible node profiles required")
            for node_id in eligible:
                for lane in self.nodes[node_id]["lanes"]:
                    Job(**self._candidate(key, node_id, lane))

    def _candidate(self, key, node_id, lane, slot=0):
        profile = self.contexts[key.protocol_sha256]["profiles"][node_id]
        overlay = (
            getattr(self, "execution_profiles", {})
            .get(key.protocol_sha256, {})
            .get(node_id, {})
        )
        profile = {
            **profile,
            **overlay,
            "binding_defaults": {
                **profile["binding_defaults"],
                **overlay.get("binding_defaults", {}),
            },
        }
        raw = self.groups[key]
        history = (
            [a for a in self._attempts() if a["binding"].key == key]
            if getattr(self, "ledgers", None)
            else []
        )
        attempt = (
            raw["attempt_id"]
            if not history
            else f"{raw['attempt_id']}-r{len(history) + 1}"
        )
        if history:
            reserved = {row["attempt_id"] for row in self.groups.values()} | {
                a["id"] for a in self._attempts()
            }
            ordinal = len(history) + 1
            while attempt in reserved:
                ordinal += 1
                attempt = f"{raw['attempt_id']}-r{ordinal}"
        binding = ExecutionBinding(
            key=key,
            attempt_id=attempt,
            host=node_id,
            gpu=lane["gpu"],
            output_uri=str(
                Path(self.nodes[node_id]["exchange_dir"])
                / "staging"
                / content_hash(attempt)
                / "output"
            ),
            **profile["binding_defaults"],
        )
        return {
            "binding": binding,
            "gpu_uuid": lane["gpu_uuid"],
            "factory": profile["factory"],
            "factory_sha256": profile["factory_sha256"],
            "user": profile.get("user"),
            **({"slot": slot} if slot else {}),
        }

    def _validate_execution_profiles(self):
        from robotactile.controller import Job

        for identity, nodes in self.execution_profiles.items():
            if identity not in self.contexts or not isinstance(nodes, dict):
                raise ValueError(
                    "execution profiles require an original protocol identity"
                )
            for node_id, profile in nodes.items():
                if node_id not in self.contexts[identity]["profiles"] or not isinstance(
                    profile, dict
                ):
                    raise ValueError(
                        "execution profiles require an original compatible node"
                    )
                if set(profile) - {
                    "binding_defaults",
                    "factory",
                    "factory_sha256",
                    "user",
                }:
                    raise ValueError(
                        "only execution infrastructure profile fields may change"
                    )
                defaults = profile.get("binding_defaults", {})
                if not isinstance(defaults, dict) or set(defaults) - {
                    "runner_path",
                    "source_sha256",
                    "environment_sha256",
                    "adapter_sha256",
                }:
                    raise ValueError("scientific binding identity cannot be overridden")
                for key in self.groups:
                    if key.protocol_sha256 == identity:
                        for lane in self.nodes[node_id]["lanes"]:
                            Job(**self._candidate(key, node_id, lane))

    def close(self):
        # Finish the current RPC before closing its database; queued handlers
        # must observe a closed authority rather than use a closed connection.
        with self.lock:
            for ledger in self.ledgers.values():
                ledger.close()
            self.ledgers.clear()
            if self._fd is not None:
                os.close(self._fd)
                self._fd = None

    def _allocations(self):
        db = next(iter(self.ledgers.values())).db
        return [
            _decode(json.loads(r[0]))
            for r in db.execute("SELECT document FROM queue_allocations ORDER BY rowid")
        ]

    def _attempts(self, node_id=None):
        return [
            a
            for ledger in self.ledgers.values()
            for a in ledger.attempts()
            if node_id is None or a["binding"].host == node_id
        ]

    def _operator_admission(self) -> dict:
        """Live operator gate, separate from immutable scientific/retry state.

        Operators replace this private file atomically. Invalid files block only
        new allocations; existing owners and publication must remain operable.
        """
        path = self.root / "operator-admission.json"
        try:
            fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        except FileNotFoundError:
            return {"state": "open", "paused_nodes": {}}
        except OSError:
            return {"state": "invalid", "paused_nodes": {}, "reason": "operator_admission_unreadable"}
        try:
            with os.fdopen(fd, "rb") as stream:
                info = _json_regular(stream.fileno())
                if (
                    info.st_uid != os.geteuid()
                    or info.st_mode & 0o077
                    or info.st_size > 65536
                ):
                    raise ValueError("unsafe operator admission file")
                payload = stream.read(65537)
                after = _json_regular(stream.fileno())
                if (
                    len(payload) > 65536
                    or not _json_unchanged(info, after)
                    or after.st_uid != os.geteuid()
                ):
                    raise ValueError("operator admission file changed or too large")
                document = json.loads(payload, object_pairs_hook=_unique)
                if (
                    not isinstance(document, dict)
                    or set(document) != {"schema", "queue_sha256", "paused_nodes"}
                    or document["schema"] != "robotactile.operator-admission.v1"
                    or document["queue_sha256"] != content_hash(self.plan)
                    or not isinstance(document["paused_nodes"], dict)
                    or any(
                        node not in self.nodes
                        or not isinstance(reason, str)
                        or not reason.strip()
                        or len(reason) > 256
                        for node, reason in document["paused_nodes"].items()
                    )
                ):
                    raise ValueError("invalid operator admission document")
                paused = document["paused_nodes"]
                return {"state": "paused" if paused else "open", "paused_nodes": paused}
        except (OSError, ValueError, UnicodeError, RecursionError):
            return {"state": "invalid", "paused_nodes": {}, "reason": "operator_admission_invalid"}

    def _operator_paused(self, node_id: str) -> bool:
        admission = self._operator_admission()
        return (
            node_id not in self.active_nodes
            or admission["state"] == "invalid"
            or node_id in admission["paused_nodes"]
        )

    def _operator_recovery(self) -> dict:
        """Hot-read exact user grants; invalid input removes grants only."""
        path = self.root / "operator-recovery.json"
        empty = {"state": "absent", "authorizations": {}}
        try:
            fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        except FileNotFoundError:
            return empty
        except OSError:
            return {**empty, "state": "invalid", "reason": "operator_recovery_unreadable"}
        try:
            with os.fdopen(fd, "rb") as stream:
                info = _json_regular(stream.fileno())
                if (
                    info.st_uid != os.geteuid()
                    or info.st_mode & 0o077
                    or info.st_size > 1048576
                ):
                    raise ValueError("unsafe operator recovery file")
                payload = stream.read(1048577)
                after = _json_regular(stream.fileno())
                if (
                    len(payload) > 1048576
                    or not _json_unchanged(info, after)
                    or after.st_uid != os.geteuid()
                ):
                    raise ValueError("operator recovery file changed or too large")
                document = json.loads(payload, object_pairs_hook=_unique)
                if (
                    not isinstance(document, dict)
                    or set(document) != {"schema", "queue_sha256", "authorizations"}
                    or document["schema"] != "robotactile.operator-recovery.v1"
                    or document["queue_sha256"] != content_hash(self.plan)
                    or not isinstance(document["authorizations"], dict)
                ):
                    raise ValueError("invalid operator recovery document")
                grants = document["authorizations"]
                allowed = {
                    "condition_artifact_missing", "worker_incomplete",
                    "reset_timeout", "episode_execution_error", "worker_lost",
                    "unhandled_execution_error",
                }
                for attempt_id, grant in grants.items():
                    if (
                        not isinstance(attempt_id, str) or not attempt_id.strip()
                        or not isinstance(grant, dict)
                        or set(grant) not in (
                            {"code", "reason", "binding_sha256"},
                            {"code", "reason", "binding_sha256", "next_attempt"},
                        )
                        or ("next_attempt" in grant and (
                            type(grant["next_attempt"]) is not int
                            or not 2 <= grant["next_attempt"] <= 10
                        ))
                        or not isinstance(grant["code"], str)
                        or grant["code"] not in allowed
                        or (grant["code"] in {"worker_lost", "unhandled_execution_error"}
                            and "next_attempt" not in grant)
                        or not isinstance(grant["reason"], str)
                        or not grant["reason"].strip()
                        or len(grant["reason"]) > 2048
                        or not isinstance(grant["binding_sha256"], str)
                        or re.fullmatch(r"[0-9a-f]{64}", grant["binding_sha256"]) is None
                    ):
                        raise ValueError("invalid operator recovery grant")
                latest = {a["binding"].key: a for a in self._attempts()}
                matched = {
                    a["id"]: grants[a["id"]]
                    for key, a in latest.items()
                    if key in self.groups
                    and a["state"] in {"blocked", "retryable"}
                    and a["failure"]
                    and a["id"] in grants
                    and grants[a["id"]]["binding_sha256"] == a["binding"].sha256
                    and grants[a["id"]]["code"] == a["failure"]["code"]
                    and (
                        a["failure"]["code"] != "worker_lost"
                        or a["failure"]["kind"] == FailureKind.TRANSIENT.value
                    )
                    and (
                        a["failure"]["code"] != "unhandled_execution_error"
                        or a["failure"]["kind"] == FailureKind.DETERMINISTIC.value
                    )
                }
                return {"state": "valid", "authorizations": matched}
        except (OSError, ValueError, UnicodeError, RecursionError):
            return {**empty, "state": "invalid", "reason": "operator_recovery_invalid"}

    def completion(self):
        moved = self._transferred_keys()
        operator_recovery = self._operator_recovery()
        recoverable = self._recoverable(operator_recovery=operator_recovery)
        latest = {a["binding"].key: a for a in self._attempts()}
        counts, unresolved = {}, []
        publications = {
            p["binding"].attempt_id: p["status"]
            for ledger in self.ledgers.values()
            for p in ledger.publication_jobs()
        }
        for key in self.groups:
            attempt = latest.get(key)
            state = (
                attempt["state"]
                if attempt
                else ("transferred" if key.token in moved else "pending")
            )
            state = completion_state(
                state,
                publication_status=publications.get(attempt["id"]) if attempt else None,
                retry_pending=key in recoverable,
            )
            counts[state] = counts.get(state, 0) + 1
            if state in {"running", "fenced", "finalizing"}:
                unresolved.append(attempt["id"])
        terminal = (
            not unresolved
            and not counts.get("pending", 0)
            and not recoverable
            and not counts.get("revoked", 0)
        )
        return {
            "terminal": terminal,
            "successful": terminal and counts.get("accepted", 0) == len(self.groups),
            "planned_groups": len(self.groups),
            "accepted_groups": counts.get("accepted", 0),
            "transferred_groups": counts.get("transferred", 0),
            "group_states": counts,
            "unresolved_attempts": sorted(unresolved),
            "recovery_pending_groups": len(recoverable),
            "operator_recovery": {
                "state": operator_recovery["state"],
                "grant_count": len(operator_recovery["authorizations"]),
                "error": operator_recovery.get("reason"),
            },
            "recovery_blockers": {
                attempt["id"]: reason
                for key, attempt in latest.items()
                if attempt["state"] in {"blocked", "retryable"}
                and (
                    reason := self.ledgers[key.protocol_sha256].recovery_blocker(
                        attempt["binding"],
                        self.recovery_policy,
                        authorized_code=self.recovery_authorizations.get(attempt["id"]),
                        operator_authorized=attempt["id"] in operator_recovery["authorizations"],
                        authorized_next_attempt=operator_recovery["authorizations"].get(attempt["id"], {}).get("next_attempt"),
                    )
                )
                is not None
            },
        }

    def _recoverable(self, *, operator_recovery=None):
        if not self.recovery_policy.enabled:
            return set()
        if operator_recovery is None:
            operator_recovery = self._operator_recovery()
        latest = {a["binding"].key: a for a in self._attempts()}
        return {
            key
            for key, attempt in latest.items()
            if attempt["state"] in {"blocked", "retryable"}
            and self.ledgers[key.protocol_sha256].schedule_recovery(
                attempt["binding"],
                self.recovery_policy,
                authorized_code=self.recovery_authorizations.get(attempt["id"]),
                operator_authorized=attempt["id"] in operator_recovery["authorizations"],
                authorized_next_attempt=operator_recovery["authorizations"].get(attempt["id"], {}).get("next_attempt"),
            )
        }

    def status(self, *, stale_after_s=30):
        from robotactile.batch_records import source_freshness
        from robotactile.planning import cohort_progress

        with self.lock:
            db = next(iter(self.ledgers.values())).db
            reports = {
                r[0]: json.loads(r[1])
                for r in db.execute("SELECT node_id,document FROM node_snapshots")
            }
            batch = self.completion()
            attempts = self._attempts()
            verified_stops = {
                node: _verified_terminal_stop(
                    reports.get(node), [a for a in attempts if a["binding"].host == node]
                )
                for node in sorted(self.active_nodes)
            }
            # Retiring a deployment does not erase an original owner's cleanup
            # or publication obligations. Use retained Ledger receipts, not a
            # paused flag or a stale retired controller's full-history snapshot.
            retired = [a for a in attempts if a["binding"].host not in self.active_nodes]
            cleanup, publications = {}, {}
            if retired:
                cleanup = {
                    row[0]: (row[1], row[2])
                    for row in db.execute(
                        "SELECT attempt_id,owner,receipt FROM supervised_executions"
                    )
                }
                publications = dict(
                    db.execute("SELECT attempt_id,status FROM publications")
                )
            retired_unresolved = []
            for attempt in retired:
                saved = cleanup.get(attempt["id"])
                closed = attempt["state"] == "revoked" and saved is None
                if saved is not None and saved[1] is not None:
                    receipt = CleanupReceipt.from_dict(json.loads(saved[1]))
                    closed = (
                        attempt["state"] in {"accepted", "blocked", "retryable", "revoked"}
                        and receipt.owner == ExecutionOwner.from_dict(
                            json.loads(saved[0])
                        )
                        and receipt.owner.binding_sha256 == attempt["binding"].sha256
                        and receipt.verified
                        and publications.get(attempt["id"], "published") == "published"
                    )
                if not closed:
                    retired_unresolved.append(attempt["id"])
            terminal_verified = (
                batch["terminal"]
                and all(verified_stops.values())
                and not retired_unresolved
            )
            lifecycle = {
                "active_nodes": sorted(self.active_nodes),
                "retired_nodes": sorted(set(self.nodes) - self.active_nodes),
                "fleet_sha256": self.fleet_sha256,
                "retired_unresolved_attempts": sorted(retired_unresolved),
                "terminal": batch["terminal"],
                "terminal_verified": terminal_verified,
                "outcome": "accepted"
                if batch["successful"]
                else "blocked"
                if batch["terminal"]
                else "unresolved",
                "controller_state": "stopped" if terminal_verified else "unverified",
                "stopped_at_unix": max(
                    reports[n]["observed_at_unix"] for n in self.active_nodes
                )
                if terminal_verified
                else None,
                "node_terminal_stops": verified_stops,
            }
            return {
                "schema": "robotactile.campaign-status.v1",
                "lineage": self.plan["lineage"],
                "queue_sha256": content_hash(self.plan),
                "execution_topology_sha256": self.topology_sha256,
                "observed_at_unix": time.time(),
                "batch": batch,
                "operator_admission": self._operator_admission(),
                "lifecycle": lifecycle,
                "cohort": cohort_progress(
                    self.plan, self._attempts(), historical=self._cohort_baseline
                ),
                "historical_excluded": len(self.excluded),
                "scheduling_transfers": [
                    json.loads(row[0])
                    for row in db.execute(
                        "SELECT document FROM scheduling_transfers ORDER BY id"
                    )
                ],
                "protocols": {
                    k: {
                        "target_groups": len(c["protocol"].group_keys()),
                        "conditions": list(c["protocol"].document["conditions"]),
                    }
                    for k, c in self.contexts.items()
                },
                "nodes": {
                    n: source_freshness(reports.get(n), stale_after_s=stale_after_s)
                    for n in self.nodes
                },
                "formal_results_added": 0,
                "acceptance_scope": "delivery_and_recorded_task_facts",
            }

    def call(self, node_id, method, *args, **kwargs):
        """Allowlisted operations. A node may mutate only its original allocation."""
        with self.lock:
            if self._fd is None:
                raise ValueError("coordinator is closed")
            if node_id not in self.nodes:
                raise ValueError("unknown node")
            if method == "descriptor":
                return self.plan
            if method == "execution_descriptor":
                return {
                    "queue_sha256": content_hash(self.plan),
                    "topology_sha256": self.topology_sha256,
                    "topology": self.execution_topology,
                }
            if method == "node_view":
                return {
                    name: self.call(node_id, name)
                    for name in (
                        "attempts",
                        "allocations",
                        "missing",
                        "publication_jobs",
                        "snapshot",
                        "completion",
                    )
                }
            if method == "enroll":
                proof = args[0]
                expected = {
                    "queue_sha256": content_hash(self.plan),
                    "sources": self.nodes[node_id].get("handoff_sources", []),
                }
                if node_id not in self.plan["nodes"]:
                    expected["execution_topology_sha256"] = self.topology_sha256
                if proof != expected:
                    raise ValueError(
                        "node must hold and verify the declared retired writer locks"
                    )
                db = next(iter(self.ledgers.values())).db
                with db:
                    db.execute(
                        "INSERT INTO queue_enrollment VALUES (?,?) ON CONFLICT(node_id) DO UPDATE SET document=excluded.document",
                        (node_id, json.dumps(proof)),
                    )
                return None
            if method == "completion":
                return self.completion()
            if method == "attempts":
                return self._attempts(node_id)
            if method == "allocations":
                return [
                    row for row in self._allocations() if row["binding"].host == node_id
                ]
            if method == "missing":
                accepted = {
                    a["binding"].key
                    for a in self._attempts()
                    if a["state"] == "accepted"
                }
                moved = self._transferred_keys()
                return tuple(
                    key
                    for key in self.groups
                    if key not in accepted and key.token not in moved
                )
            if method == "publication_jobs":
                return [
                    p
                    for ledger in self.ledgers.values()
                    for p in ledger.publication_jobs()
                    if p["binding"].host == node_id
                ]
            if method == "snapshot":
                return {
                    "operator_admission": self._operator_admission(),
                    "protocols": {
                        key: ledger.snapshot() for key, ledger in self.ledgers.items()
                    },
                    "batch": self.completion(),
                    "captured_at_unix": time.time(),
                    "historical_excluded": len(self.excluded),
                    "formal_results_added": 0,
                }
            if method == "report_node":
                report = args[0]
                if report["node"]["node_id"] != node_id:
                    raise ValueError("foreign node snapshot")
                db = next(iter(self.ledgers.values())).db
                with db:
                    old = db.execute(
                        "SELECT document FROM node_snapshots WHERE node_id=?",
                        (node_id,),
                    ).fetchone()
                    if (
                        old
                        and json.loads(old[0])["observed_at_unix"]
                        > report["observed_at_unix"]
                    ):
                        return None
                    db.execute(
                        "INSERT INTO node_snapshots VALUES (?,?) ON CONFLICT(node_id) DO UPDATE SET document=excluded.document",
                        (node_id, json.dumps(report)),
                    )
                return None
            if method == "next_job":
                gpu_uuid = args[0]
                slot = kwargs.get("slot", 0)
                if type(slot) is not int or slot < 0:
                    raise ValueError("nonnegative integer slot required")
                excluded = kwargs.get("exclude_keys", ())
                if (
                    not isinstance(excluded, (tuple, list))
                    or len(excluded) > len(self.nodes[node_id]["lanes"]) * self.lane_policy.slots(node_id)
                    or any(not isinstance(key, str) for key in excluded)
                ):
                    raise ValueError("bounded local admission exclusions required")
                excluded = set(excluded)
                lane = next(
                    item
                    for item in self.nodes[node_id]["lanes"]
                    if item["gpu_uuid"] == gpu_uuid
                )
                allocations = self._allocations()
                allocation_slots = {
                    row["binding"].attempt_id: row.get("slot", 0)
                    for row in allocations
                }
                active = [
                    a
                    for a in self._attempts(node_id)
                    if a["binding"].gpu == lane["gpu"]
                    and allocation_slots.get(a["binding"].attempt_id, 0) == slot
                    and a["state"] in {"running", "fenced"}
                ]
                if active:
                    return next(
                        row
                        for row in allocations
                        if row["binding"] == active[0]["binding"]
                    )
                if not self.lane_policy.allows(node_id, lane["gpu"], slot):
                    return None
                if self._operator_paused(node_id):
                    return None
                if not self._node_enrolled(node_id):
                    return None  # Initial drain is complete only after every source node confirms.
                recoverable = self._recoverable()
                latest = {a["binding"].key: a for a in self._attempts()}
                moved = self._transferred_keys()
                # Frozen declaration order; never prefer successful/easy groups.
                return next(
                    (
                        self._candidate(k, node_id, lane, slot)
                        for k in self.groups
                        if k.token not in moved
                        and k.token not in excluded
                        and (
                            k not in latest
                            or latest[k]["state"] == "revoked"
                            or (
                                k in recoverable
                                and latest[k]["retry_after"] <= time.time()
                            )
                        )
                        and node_id in self.contexts[k.protocol_sha256]["profiles"]
                    ),
                    None,
                )
            if method == "claim":
                job = args[0]
                slot = job.get("slot", 0)
                if type(slot) is not int or slot < 0:
                    raise LeaseConflict("nonnegative integer allocation slot required")
                if slot == 0 and "slot" in job:
                    job = {key: value for key, value in job.items() if key != "slot"}
                binding = job["binding"]
                if binding.key not in self.groups or binding.host != node_id:
                    raise LeaseConflict("foreign allocation")
                if binding.key.token in self._transferred_keys():
                    raise LeaseConflict("group scheduling authority transferred")
                old = next(
                    (
                        row
                        for row in self._allocations()
                        if row["binding"].attempt_id == binding.attempt_id
                    ),
                    None,
                )
                if old is not None:
                    if old != job:
                        raise LeaseConflict(
                            "claim acknowledgement belongs to another binding"
                        )
                    if any(
                        a["id"] == binding.attempt_id and a["state"] == "revoked"
                        for a in self._attempts()
                    ):
                        raise LeaseConflict(
                            "revoked allocation cannot be acknowledged or launched"
                        )
                    return None
                if self._operator_paused(node_id):
                    raise LeaseConflict("operator admission paused for node " + node_id)
                if not self._node_enrolled(node_id):
                    raise LeaseConflict(
                        "node handoff is incomplete; no new scientific claim"
                    )
                if "scheduling_transfer" in self.plan:
                    from robotactile.scheduling_transfer import (
                        verify_execution_upgrade,
                        verify_transfer,
                    )

                    verify_transfer(self.plan, full=False, target_state=self.root)
                    verify_execution_upgrade(
                        self.plan, self.root, self.execution_profiles
                    )
                lane = next(
                    item
                    for item in self.nodes[node_id]["lanes"]
                    if item["gpu_uuid"] == job["gpu_uuid"]
                )
                if not self.lane_policy.allows(node_id, lane["gpu"], slot):
                    raise LeaseConflict("GPU or slot is outside infrastructure admission")
                allocations = {
                    row["binding"].attempt_id: row for row in self._allocations()
                }
                if any(
                    a["binding"].gpu == lane["gpu"]
                    and a["state"] in {"running", "fenced"}
                    and allocations.get(a["binding"].attempt_id, {}).get("slot", 0) == slot
                    for a in self._attempts(node_id)
                ):
                    raise LeaseConflict("physical GPU logical slot is already owned")
                if job != self._candidate(binding.key, node_id, lane, slot):
                    raise LeaseConflict(
                        "allocation differs from frozen queue declaration"
                    )
                history = [
                    a for a in self._attempts() if a["binding"].key == binding.key
                ]
                if (
                    history
                    and history[-1]["state"] != "revoked"
                    and binding.key not in self._recoverable()
                ):
                    raise LeaseConflict(
                        "group lacks healthy published recovery admission"
                    )
                self.ledgers[binding.key.protocol_sha256].claim(
                    binding, allocation=_encode(job)
                )
                return None
            if method not in _METHODS:
                raise ValueError("unsupported coordinator operation")
            binding = args[0]
            if not isinstance(binding, ExecutionBinding) or binding.host != node_id:
                raise LeaseConflict("foreign execution binding")
            allocation = next(
                (j for j in self._allocations() if j["binding"] == binding), None
            )
            if allocation is None:
                raise LeaseConflict("binding has no original queue allocation")
            return getattr(self.ledgers[binding.key.protocol_sha256], method)(
                *args, **kwargs
            )

    def _node_enrolled(self, node_id):
        enrolled = self._enrolled()
        if not (set(self.plan["nodes"]) <= enrolled and node_id in enrolled):
            return False
        if node_id not in self.plan["nodes"]:
            db = next(iter(self.ledgers.values())).db
            row = db.execute(
                "SELECT document FROM queue_enrollment WHERE node_id=?", (node_id,)
            ).fetchone()
            return json.loads(row[0]).get("execution_topology_sha256") == self.topology_sha256
        return True

    def _enrolled(self):
        db = next(iter(self.ledgers.values())).db
        return {row[0] for row in db.execute("SELECT node_id FROM queue_enrollment")}

    def _transferred_keys(self):
        from robotactile.scheduling_transfer import transferred_keys

        return transferred_keys(next(iter(self.ledgers.values())).db)


class QueueViewPending(ConnectionError):
    """The control path must wait for a fresh asynchronous coordinator frame."""


class QueueLedger:
    """Node-scoped facade: no local science DB and no new control loop."""

    _READ_METHODS = frozenset(
        {"attempts", "missing", "publication_jobs", "snapshot", "completion"}
    )

    def __init__(
        self,
        coordinator: Coordinator | str,
        node_id: str,
        *,
        token: str = "",
        expected_sha256: str,
        timeout_s: float = 30,
        initialization_timeout_s: float = 90,
    ):
        for value in (timeout_s, initialization_timeout_s):
            if (
                isinstance(value, bool)
                or not isinstance(value, (int, float))
                or not math.isfinite(value)
                or value <= 0
            ):
                raise ValueError("transport timeouts must be finite and positive")
        if initialization_timeout_s > 90:
            raise ValueError("initial read budget cannot exceed 90 seconds")
        self.target, self.node_id, self.token, self.timeout_s = (
            coordinator,
            node_id,
            token,
            timeout_s,
        )
        self.available, self._cache, self._in_tick = True, {}, False
        self._candidate_jobs = {}
        self._allocation_jobs = {}
        self._cache_dirty = False
        self._pending_calls: dict[Future, tuple] = {}
        self._generation = 0
        self._view_serial = 0
        self._frame_at = 0.0
        self._read_future = None
        self._read_pool = ThreadPoolExecutor(
            max_workers=1, thread_name_prefix="queue-read"
        )
        self._read_retry_at = 0.0
        self._read_failures = 0
        self._closed = False
        self._report_condition = threading.Condition()
        self._report_latest = None
        self._report_thread = None
        self._report_error = None
        self._report_sent_at = None
        self._report_closing = False
        self._report_deadline = None
        self._report_close_attempts = 0
        self._rpc_lock = threading.Lock()
        self._rpc_serial = 0
        self._rpc_inflight = {}
        self._rpc_last_call = None
        if isinstance(coordinator, str):
            parsed = urlsplit(coordinator)
            if (
                parsed.scheme != "http"
                or parsed.hostname not in {"127.0.0.1", "localhost", "::1"}
                or parsed.username
                or parsed.password
            ):
                raise ValueError("coordinator requires a loopback SSH tunnel")
        self._initialization_deadline = time.monotonic() + initialization_timeout_s
        try:
            self.plan = self._initial_read("descriptor")
            if content_hash(self.plan) != expected_sha256:
                raise ValueError(
                    "coordinator queue identity differs from node declaration"
                )
            descriptor = self._initial_read("execution_descriptor")
            from robotactile.execution_topology import effective_execution_plan

            overlay = descriptor["topology"]
            if (set(descriptor) != {"queue_sha256", "topology_sha256", "topology"}
                    or descriptor["queue_sha256"] != expected_sha256
                    or descriptor["topology_sha256"] != (
                        content_hash(overlay) if overlay is not None else None)):
                raise ValueError("execution descriptor differs from frozen queue authorization")
            self.execution_plan = effective_execution_plan(self.plan, overlay)
            self.topology_sha256 = descriptor["topology_sha256"]
            from robotactile.lane_policy import load_lane_policy

            self.lane_policy = load_lane_policy(self.plan, execution_plan=self.execution_plan)
            self.protocols = {
                p.sha256: p
                for p in (
                    FrozenProtocol.from_dict(c["protocol"])
                    for c in self.plan["contexts"]
                )
            }
            self._initial_read("node_view")
        finally:
            self._initialization_deadline = None

    def _initial_read(self, method):
        """Retry startup descriptor and view reads within one total budget."""
        if method not in {"descriptor", "execution_descriptor", "node_view"}:
            raise ValueError(
                "initial transport retries are restricted to read-only setup"
            )
        delay = 1.0
        for attempt in range(12):
            try:
                return self.call(method)
            except ConnectionError:
                remaining = self._initialization_deadline - time.monotonic()
                if attempt == 11 or remaining <= 0:
                    raise
                time.sleep(min(delay, remaining))
                delay = min(delay * 2, 10.0)
        raise AssertionError("bounded initial read loop exhausted")

    def connected(self):
        if self._in_tick:
            return self.available
        try:
            self.call("attempts")
            return self.available
        except ConnectionError:
            return False

    def begin_tick(self):
        """Cache a read frame until a state transition changes its facts."""
        self._in_tick = False
        if isinstance(self.target, Coordinator):
            self.call("node_view")
        else:
            self._prefetch_view()
        self._in_tick = True

    def _prefetch_view(self):
        """Only the control thread installs frames; background IO cannot write state."""
        now = time.monotonic()
        if self._read_future is not None and self._read_future.done():
            future, self._read_future = self._read_future, None
            generation, serial, started = self._read_identity
            current = (
                (generation, serial) == (self._generation, self._view_serial)
                and not self._writes_pending()
            )
            try:
                result = future.result()
            except ConnectionError:
                if current:
                    self.available = False
                    self._read_failures += 1
                    self._read_retry_at = now + min(
                        30, 2 ** min(self._read_failures - 1, 5)
                    )
            else:
                if current:
                    self._remember("node_view", (), {}, result)
                    # node_view holds the authority lock while capturing its
                    # snapshot. Request queueing is not the age of that state;
                    # time spent waiting to install the result still is.
                    captured = result.get("snapshot", {}).get("captured_at_unix")
                    wall_now = time.time()
                    if (
                        type(captured) in (int, float)
                        and math.isfinite(captured)
                        and captured <= wall_now
                    ):
                        self._frame_at = time.monotonic() - (wall_now - captured)
                    else:
                        self._frame_at = started
                    self.available = True
                    self._read_failures = 0
                    self._read_retry_at = 0.0
        now = time.monotonic()
        if now - self._frame_at > 30:
            self.available = False
        if (
            not self._closed
            and not self._writes_pending()
            and self._read_future is None
            and now >= self._read_retry_at
        ):
            self._read_identity = (self._generation, self._view_serial, now)
            self._read_future = self._read_pool.submit(
                self._request, "node_view", (), {}
            )

    def end_tick(self):
        self._in_tick = False

    def _writes_pending(self) -> bool:
        return any(
            method in _STATE_WRITES
            for calls in self._pending_calls.values()
            for method, _args, _kwargs in calls
        )

    def start_calls(self, pool: ThreadPoolExecutor, calls: tuple) -> Future:
        """Submit one ordered RPC group; only the caller changes facade state.

        No transport retry is implicit: a lost acknowledgement remains an
        uncertain write for the controller to reconcile against a fresh view.
        """
        if self._closed:
            raise RuntimeError("coordinator facade is closed")
        if isinstance(self.target, Coordinator):
            raise ValueError("asynchronous calls require an HTTP coordinator")
        calls = tuple(
            (method, deepcopy(tuple(args)), deepcopy(dict(kwargs)))
            for method, args, kwargs in calls
        )
        if not calls:
            raise ValueError("an RPC group must contain at least one call")
        if any(method in _STATE_WRITES for method, _args, _kwargs in calls):
            self._cache_dirty = True
            self._generation += 1
        future = pool.submit(self._request_calls, calls)
        self._pending_calls[future] = calls
        return future

    def _request_calls(self, calls: tuple) -> tuple:
        results = []
        for method, args, kwargs in calls:
            try:
                result = self._request(method, args, kwargs)
            except LeaseConflict:
                if method != "record_progress":
                    raise
                result = None
            results.append(result)
        return tuple(results)

    def finish_calls(self, future: Future) -> tuple:
        """Consume a ready group on the control thread, without waiting."""
        if future not in self._pending_calls:
            raise ValueError("unknown or already consumed RPC group")
        if not future.done():
            raise QueueViewPending("coordinator RPC group is pending")
        calls = self._pending_calls.pop(future)
        if any(method in _STATE_WRITES for method, _args, _kwargs in calls):
            # Invalidate reads started while this write was still executing.
            self._cache_dirty = True
            self._generation += 1
        try:
            results = future.result()
        except ConnectionError:
            self.available = False
            raise
        self.available = True
        for (method, args, kwargs), result in zip(calls, results, strict=True):
            self._remember(method, args, kwargs, result)
        return results

    def _fresh_tick_view(self) -> None:
        if self._in_tick and isinstance(self.target, str):
            self._prefetch_view()
            if self._cache_dirty:
                raise QueueViewPending("fresh coordinator view is pending")
        else:
            self.call("node_view")

    def call(self, method, *args, **kwargs):
        # An acknowledgement may be lost after a committed write. Invalidate
        # before dispatch, so subsequent decisions require a fresh read frame.
        # Progress/heartbeat records do not change queue placement or outbox state.
        if method in _STATE_WRITES:
            self._cache_dirty = True
            self._generation += 1
        if isinstance(self.target, Coordinator):
            result = self.target.call(self.node_id, method, *args, **kwargs)
            self.available = True
            return self._remember(method, args, kwargs, result)
        try:
            result = self._request(method, args, kwargs)
        except ConnectionError as exc:
            return self._unavailable(method, args, exc)
        self.available = True
        return self._remember(method, args, kwargs, result)

    def _request(self, method, args, kwargs):
        """Bounded, redacted transport observation; never changes availability."""
        started, monotonic_started = time.time(), time.monotonic()
        with self._rpc_lock:
            self._rpc_serial += 1
            serial = self._rpc_serial
            record = {
                "method": method
                if method
                in _METHODS | self._READ_METHODS
                | {
                    "descriptor",
                    "execution_descriptor",
                    "node_view",
                    "allocations",
                    "report_node",
                    "enroll",
                    "next_job",
                }
                else "unknown",
                "started_at_unix": started,
                "ended_at_unix": None,
                "duration_s": None,
                "outcome": "inflight",
                "failure_category": None,
            }
            # Control, read and report normally have one call each. Cap retained
            # records even if an accidental extra caller overlaps them.
            if len(self._rpc_inflight) < 16:
                self._rpc_inflight[serial] = record
        outcome, category = "interrupted", "interrupted"
        try:
            result = self._request_http(method, args, kwargs)
        except Exception as exc:
            cause = exc.__cause__ or exc
            if isinstance(cause, urllib.error.URLError) and not isinstance(
                cause, urllib.error.HTTPError
            ):
                cause = cause.reason
            category = (
                "http_error"
                if isinstance(cause, urllib.error.HTTPError)
                else "timeout"
                if isinstance(cause, TimeoutError)
                else "connection_error"
                if isinstance(exc, ConnectionError)
                else "lease_conflict"
                if isinstance(exc, LeaseConflict)
                else "request_rejected"
                if isinstance(exc, ValueError)
                else "unexpected_error"
            )
            outcome = "failed"
            raise
        else:
            category, outcome = None, "succeeded"
            return result
        finally:
            with self._rpc_lock:
                self._rpc_inflight.pop(serial, None)
                self._rpc_last_call = {
                    **record,
                    "ended_at_unix": time.time(),
                    "duration_s": max(0.0, time.monotonic() - monotonic_started),
                    "outcome": outcome,
                    "failure_category": category,
                }

    def transport_status(self) -> dict:
        """Local facts only, with no request bodies, URLs, credentials or errors."""
        with self._rpc_lock:
            rpc = {
                "inflight": [dict(value) for value in self._rpc_inflight.values()],
                "last_call": dict(self._rpc_last_call) if self._rpc_last_call else None,
            }
        with self._report_condition:
            report = {
                "pending": self._report_latest is not None,
                "error_category": self._report_error,
                "sent_at_unix": self._report_sent_at,
            }
        return {
            "rpc": rpc,
            "report": report,
            "read": {
                "inflight": self._read_future is not None
                and not self._read_future.done(),
                "failure_count": self._read_failures,
                "cache_dirty": self._cache_dirty,
                "pending_call_groups": len(self._pending_calls),
                "frame_age_s": max(0.0, time.monotonic() - self._frame_at),
            },
            "available": self.available,
        }

    def _request_http(self, method, args, kwargs):
        """HTTP only: background telemetry must not mutate availability or caches."""
        body = json.dumps(
            _encode(
                {
                    "node_id": self.node_id,
                    "method": method,
                    "args": tuple(args),
                    "kwargs": kwargs,
                }
            )
        ).encode()
        headers = {
            "Authorization": "Bearer " + self.token,
            "Content-Type": "application/json",
            "Accept-Encoding": "gzip",
        }
        if method == "report_node" and len(body) >= 65536:
            body = gzip.compress(body, mtime=0)
            headers["Content-Encoding"] = "gzip"
        request = urllib.request.Request(self.target, body, headers)
        timeout = self.timeout_s
        if method == "report_node" and self._report_deadline is not None:
            remaining = self._report_deadline - time.monotonic()
            if remaining <= 0:
                raise ConnectionError("node report close budget exhausted")
            timeout = min(timeout, remaining)
        if self._initialization_deadline is not None:
            remaining = self._initialization_deadline - time.monotonic()
            if remaining <= 0:
                raise ConnectionError("initial read budget exhausted")
            timeout = min(timeout, remaining)
        try:
            request_deadline = time.monotonic() + timeout
            with urllib.request.urlopen(request, timeout=timeout) as response:
                data = self._read_response(response, request_deadline)
                encoding = response.headers.get("Content-Encoding", "identity").lower()
            if len(data) > _MAX_BYTES:
                raise ValueError("oversized coordinator reply")
            if encoding == "gzip":
                decoder = zlib.decompressobj(wbits=31)
                data = decoder.decompress(data, _MAX_BYTES + 1)
                if len(data) > _MAX_BYTES or decoder.unconsumed_tail:
                    raise ValueError("oversized decompressed coordinator reply")
                if not decoder.eof:
                    raise HTTPException("incomplete compressed coordinator reply")
                if decoder.unused_data:
                    raise ValueError("trailing compressed coordinator reply")
            elif encoding != "identity":
                raise ValueError("unsupported coordinator response encoding")
        except urllib.error.HTTPError as exc:
            if exc.code >= 500:
                raise ConnectionError("coordinator HTTP transport unavailable") from exc
            raise ValueError(f"coordinator request rejected: HTTP {exc.code}") from exc
        except (
            urllib.error.URLError,
            TimeoutError,
            ConnectionError,
            HTTPException,
            zlib.error,
        ) as exc:
            raise ConnectionError("coordinator HTTP transport unavailable") from exc
        try:
            reply = json.loads(data)
        except (ValueError, UnicodeError) as exc:
            raise ConnectionError("coordinator reply unavailable") from exc
        if "error" in reply:
            cls = LeaseConflict if reply["error"] == "LeaseConflict" else ValueError
            raise cls(reply["message"])
        return _decode(reply["result"])

    def _remember(self, method, args, kwargs, result):
        if method == "node_view":
            if self._writes_pending():
                return result
            self._cache.update(result)
            self._index_allocations(result["allocations"])
            self._cache_dirty = False
            self._view_serial += 1
            self._frame_at = time.monotonic()
        elif method == "allocations" and not args:
            self._index_allocations(result)
        if not args and method in self._READ_METHODS | {"allocations"}:
            self._cache[method] = result
        return result

    def _index_allocations(self, rows):
        from robotactile.controller import Job

        jobs = {}
        for row in rows:
            job = Job(**row)
            if job.binding.host != self.node_id:
                raise LeaseConflict("allocation belongs to another node")
            digest = job.binding.sha256
            if digest in jobs and jobs[digest] != job:
                raise LeaseConflict("conflicting allocations for one complete binding")
            jobs[digest] = job
        self._allocation_jobs = jobs

    def _allocation_job(self, binding):
        if binding.host != self.node_id:
            raise LeaseConflict("binding belongs to another node")
        job = self._allocation_jobs.get(binding.sha256)
        if self._cache_dirty or job is None:
            # Writes invalidate the frame; a missing binding may also have been
            # committed by another connection. Refresh once, never reconstruct
            # its factory or substitute another attempt with the same key.
            self._cache_dirty = True
            self._fresh_tick_view()
            job = self._allocation_jobs.get(binding.sha256)
        return job if job is not None and job.binding == binding else None

    @staticmethod
    def _read_response(response, deadline):
        """Bound bytes and elapsed read time even when a peer sends slow chunks."""
        chunks, count = [], 0
        while count <= _MAX_BYTES:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError("coordinator response read budget exhausted")
            sock = getattr(
                getattr(getattr(response, "fp", None), "raw", None), "_sock", None
            )
            if sock is not None:
                sock.settimeout(remaining)
            chunk = response.read1(min(65536, _MAX_BYTES + 1 - count))
            if not chunk:
                break
            chunks.append(chunk)
            count += len(chunk)
        return b"".join(chunks)

    def _unavailable(self, method, args, exc):
        self.available = False
        if not args and method in self._cache:
            return self._cache[method]
        raise ConnectionError(
            "coordinator unavailable; original owners retained"
        ) from exc

    def job(self, binding):
        job = self._allocation_job(binding)
        if job is None:
            raise LeaseConflict("complete binding has no coordinator allocation")
        return job

    def next_job(self, gpu_uuid, *, exclude_keys=(), slot=0):
        from robotactile.controller import Job

        row = self.call("next_job", gpu_uuid, exclude_keys=tuple(exclude_keys), slot=slot)
        job = Job(**row) if row is not None else None
        if job is not None:
            self._candidate_jobs[job.binding.sha256] = job
        return job

    def claim(self, binding):
        from robotactile.controller import job_dict

        job = self.next_job_for_binding(binding)
        return self.call("claim", {**job_dict(job), "binding": job.binding})

    def next_job_for_binding(self, binding):
        cached = self._candidate_jobs.get(binding.sha256)
        if cached is not None and cached.binding == binding:
            return cached
        original = self._allocation_job(binding)
        if original is not None:
            return original
        lane = next(
            item
            for item in self.execution_plan["nodes"][self.node_id]["lanes"]
            if item["gpu"] == binding.gpu
        )
        for slot in range(self.lane_policy.slots(self.node_id)):
            candidate = self.next_job(lane["gpu_uuid"], slot=slot)
            if candidate is not None and candidate.binding == binding:
                return candidate
        raise LeaseConflict("binding is not the coordinator's current candidate")

    def __getattr__(self, method):
        if method not in _METHODS | self._READ_METHODS | {
            "report_node",
            "enroll",
        }:
            raise AttributeError(method)

        def operation(*args, **kwargs):
            if self._in_tick and not args and not kwargs and method in self._cache:
                if self._cache_dirty:
                    # Never reuse an old outbox after accepted/error/retry commit.
                    # A failed refresh raises, retaining original attempt owners.
                    self._fresh_tick_view()
                return self._cache[method]
            return self.call(method, *args, **kwargs)

        return operation

    def report_node(self, snapshot):
        if isinstance(self.target, Coordinator):
            return self.call("report_node", snapshot)
        with self._report_condition:
            if self._report_closing:
                raise RuntimeError("node reporting is closed")
            # At most one in-flight and one latest snapshot. Final-status code
            # mutates its input, so the reporter owns an independent copy.
            self._report_latest = deepcopy(snapshot)
            if self._report_thread is None:
                self._report_thread = threading.Thread(
                    target=self._report_loop, name="queue-report", daemon=True
                )
                self._report_thread.start()
            self._report_condition.notify_all()

    def _report_loop(self):
        retry_at, failures = 0.0, 0
        while True:
            with self._report_condition:
                while True:
                    now = time.monotonic()
                    if self._report_closing and (
                        self._report_latest is None
                        or self._report_close_attempts >= 3
                        or now >= self._report_deadline
                    ):
                        return
                    if self._report_latest is not None and now >= retry_at:
                        break
                    delay = max(0.01, retry_at - now) if self._report_latest else None
                    if self._report_closing:
                        delay = min(delay, max(0, self._report_deadline - now))
                    self._report_condition.wait(timeout=delay)
                snapshot, self._report_latest = self._report_latest, None
                closing_attempt = self._report_closing
                if closing_attempt:
                    self._report_close_attempts += 1
            try:
                self._request("report_node", (snapshot,), {})
            except Exception as exc:
                with self._report_condition:
                    self._report_error = type(exc).__name__
                    # Never replace a newer pending snapshot with a failed old
                    # one. Keep the final snapshot until acknowledged or budgeted
                    # close ends; the durable local status remains authoritative.
                    if self._report_latest is None:
                        self._report_latest = snapshot
                    if self._report_closing and not closing_attempt:
                        self._report_close_attempts += 1
                failures += 1
                retry_at = time.monotonic() + min(30, 2 ** min(failures - 1, 5))
            else:
                with self._report_condition:
                    self._report_error = None
                    self._report_sent_at = snapshot.get("observed_at_unix")
                failures, retry_at = 0, 0.0

    def close(self):
        # Draining telemetry never closes the shared coordinator or remote owners.
        pending = tuple(self._pending_calls)
        if pending:
            budget = min(59, self.timeout_s * max(map(len, self._pending_calls.values())))
            if wait(pending, timeout=budget).not_done:
                raise RuntimeError("coordinator RPCs did not stop; controller ownership retained")
        self._closed = True
        self._read_pool.shutdown(wait=False, cancel_futures=True)
        with self._report_condition:
            if not self._report_closing:
                self._report_closing = True
                self._report_deadline = time.monotonic() + min(
                    59, 3 * self.timeout_s + 1
                )
            self._report_condition.notify_all()
        if self._report_thread is not None:
            self._report_thread.join(
                timeout=max(0, self._report_deadline - time.monotonic())
            )


def coordinator_server(
    coordinator: Coordinator, tokens: dict[str, str], *, port: int = 0
):
    """Return a loopback server. Tokens are private node capabilities, not hashes."""
    if set(tokens) != set(coordinator.nodes) or any(
        len(t) < 32 for t in tokens.values()
    ):
        raise ValueError(
            "one private token of at least 32 characters per node required"
        )
    health_body = json.dumps(
        {
            "schema": "robotactile.coordinator-health.v1",
            "queue_sha256": content_hash(coordinator.plan),
        }
    ).encode()

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            # Transport identity only: no tokens, ledger reads or scheduling.
            if self.path != "/healthz":
                self.send_error(404)
                return
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(health_body)))
            self.end_headers()
            self.wfile.write(health_body)

        def do_POST(self):
            try:
                length = int(self.headers.get("Content-Length", "0"))
                if not 0 < length <= _MAX_BYTES:
                    self.send_error(413)
                    return
                payload = self.rfile.read(length)
                encoding = self.headers.get("Content-Encoding", "identity").lower()
                if encoding == "gzip":
                    decoder = zlib.decompressobj(wbits=31)
                    try:
                        payload = decoder.decompress(payload, _MAX_BYTES + 1)
                    except zlib.error:
                        self.send_error(400)
                        return
                    if len(payload) > _MAX_BYTES or decoder.unconsumed_tail:
                        self.send_error(413)
                        return
                    if not decoder.eof or decoder.unused_data:
                        self.send_error(400)
                        return
                elif encoding != "identity":
                    self.send_error(415)
                    return
                data = _decode(json.loads(payload))
                node = data["node_id"]
                supplied = self.headers.get("Authorization", "")
                if node not in tokens or not hmac.compare_digest(
                    supplied, "Bearer " + tokens[node]
                ):
                    self.send_error(403)
                    return
                try:
                    result = coordinator.call(
                        node, data["method"], *data["args"], **data["kwargs"]
                    )
                    reply = {"result": _encode(result)}
                except (ValueError, KeyError, TypeError, LeaseConflict) as exc:
                    reply = {"error": type(exc).__name__, "message": str(exc)}
                body = json.dumps(reply).encode()
                if len(body) > _MAX_BYTES:
                    self.send_error(413)
                    return
                encoding = None
                if "gzip" in {
                    part.strip().lower()
                    for part in self.headers.get("Accept-Encoding", "").split(",")
                }:
                    compressed = gzip.compress(body, mtime=0)
                    if len(compressed) < len(body):
                        body, encoding = compressed, "gzip"
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Vary", "Accept-Encoding")
                if encoding:
                    self.send_header("Content-Encoding", encoding)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            except (ValueError, KeyError, TypeError):
                self.send_error(400)

        def log_message(self, *_):
            pass  # Never log tokens or protocol payloads.

    return ThreadingHTTPServer(("127.0.0.1", port), Handler)


def serve_coordinator(
    plan_path: Path,
    root: Path,
    tokens_path: Path,
    *,
    port=0,
    historical_sources=(),
    recovery_policy=None,
    recovery_authorizations=None,
    execution_profiles=None,
    fleet_path: Path | None = None,
):
    """One finite campaign's persistent control service, with a read-only status file."""
    import secrets
    import signal
    import stat

    coordinator = Coordinator(
        root,
        read_queue_document(plan_path),
        historical_sources=[read_json(path) for path in historical_sources],
        recovery_policy=recovery_policy,
        recovery_authorizations=recovery_authorizations,
        execution_profiles=execution_profiles,
        deployment_fleet=read_queue_document(fleet_path) if fleet_path else None,
    )
    if not tokens_path.exists():
        write_json(
            tokens_path, {node: secrets.token_urlsafe(32) for node in coordinator.nodes}
        )
        tokens_path.chmod(0o600)
    info = tokens_path.lstat()
    if (
        not stat.S_ISREG(info.st_mode)
        or info.st_uid != os.geteuid()
        or info.st_mode & 0o077
    ):
        coordinator.close()
        raise ValueError(
            "coordinator credentials must be an owned private regular file"
        )
    server = coordinator_server(coordinator, read_json(tokens_path), port=port)
    stop = threading.Event()
    old = {
        sig: signal.signal(sig, lambda *_: stop.set())
        for sig in (signal.SIGINT, signal.SIGTERM)
    }
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        while not stop.is_set():
            write_json(
                Path(root) / "status.json",
                {
                    **coordinator.status(),
                    "endpoint": f"http://127.0.0.1:{server.server_port}",
                },
                replace=True,
            )
            stop.wait(2)
    finally:
        server.shutdown()
        server.server_close()
        thread.join()
        coordinator.close()
        for sig, handler in old.items():
            signal.signal(sig, handler)
