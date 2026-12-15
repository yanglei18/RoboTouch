"""Pure engineering-plan expansion; execution stays in the shared supervisor."""

from __future__ import annotations

import hashlib
import re
from copy import deepcopy
from dataclasses import asdict
from pathlib import Path
from typing import Any, Mapping, Sequence

from robotactile import qualification_runtime
from robotactile.continuation import AcceptedIndex
from robotactile.controller import Job
from robotactile.protocol import FrozenProtocol, GroupKey, content_hash
from robotactile.qualification_runtime import (
    clean_cases,
    engineering_protocol,
    live_protocol,
)
from robotactile.results import ExecutionBinding


def execution_lineage(value: str) -> str:
    """A filename-safe label, not a scientific configuration or retry policy."""
    if not isinstance(value, str) or not re.fullmatch(
        r"[A-Za-z0-9][A-Za-z0-9_-]{0,79}", value
    ):
        raise ValueError("lineage must be a safe label of 1..80 characters")
    return value


def _union_accepted(left: dict | None, right: dict) -> dict:
    """Scheduling metadata union only; conflicting artifact identities fail closed."""
    if left is None:
        return right
    indices = [
        AcceptedIndex.from_dict(d["index"], expected_sha256=d["sha256"])
        for d in (left, right)
    ]
    if indices[0].document["protocol_sha256"] != indices[1].document["protocol_sha256"]:
        raise ValueError("cannot union foreign accepted index protocols")
    groups = {}
    for index in indices:
        for row in index.document["groups"]:
            key = (row["model"], row["task"], row["seed"])
            if (
                key in groups
                and groups[key]["artifact_sha256"] != row["artifact_sha256"]
            ):
                raise ValueError("conflicting historical accepted artifact")
            groups.setdefault(key, row)
    document = {
        "schema": "robotactile.accepted-index.v1",
        "protocol_sha256": indices[0].document["protocol_sha256"],
        "source": {
            "kind": "trusted-ledger-metadata",
            "indices": [
                {
                    "sha256": index.descriptor["sha256"],
                    "source": index.document["source"],
                }
                for index in indices
            ],
            "scope": "scheduling exclusion; not independent scientific revalidation",
        },
        "groups": [groups[key] for key in sorted(groups)],
    }
    return AcceptedIndex.from_dict(
        document, expected_sha256=content_hash(document)
    ).descriptor


def _recovery_blocker(attempts: Sequence[dict], reason: str | None) -> str | None:
    """The planner's existing admission gates, also exposed as recorded reasons."""
    from robotactile.results import CleanupReceipt

    latest = max(attempts, key=lambda a: (a["updated"], a["id"]))
    if any(a["state"] in {"running", "fenced", "finalizing"} for a in attempts):
        return "unresolved_original_owner"
    if latest["accepted"]:
        return "already_accepted"
    if latest["state"] not in {"blocked", "retryable"}:
        return "not_recoverable_terminal_state"
    if not reason:
        return "repair_reason_required"
    receipt = CleanupReceipt.from_dict(latest["receipt"]) if latest["receipt"] else None
    if receipt is None or not receipt.verified or receipt.gpu_healthy is not True:
        return "verified_healthy_cleanup_required"
    if len(attempts) >= 3:
        return "attempt_budget_exhausted"
    failures = [
        a["failure"]
        for a in sorted(attempts, key=lambda a: (a["updated"], a["id"]))
        if a["failure"]
    ]
    if len(failures) >= 2 and failures[-1]["code"] == failures[-2]["code"]:
        return "repeated_failure_code"
    return None


def _cohort_evidence(records: dict, repaired_attempts: Mapping[str, str]) -> dict:
    history: dict[GroupKey, list[dict]] = {}
    for attempt in records["attempts"]:
        history.setdefault(
            ExecutionBinding.from_dict(attempt["binding"]).key, []
        ).append(attempt)
    rows = []
    for key, attempts in history.items():
        latest = max(attempts, key=lambda a: (a["updated"], a["id"]))
        rows.append(
            {
                "key": asdict(key),
                "attempt_id": latest["id"],
                "recorded_state": latest["state"],
                "failure": latest["failure"],
                "recovery_blocker": _recovery_blocker(
                    attempts, repaired_attempts.get(latest["id"])
                ),
            }
        )
    return {"sources": records["sources"], "groups": rows}


def _current_recovery_blocker(attempt: dict) -> str | None:
    """An existing owner and a terminal recovery gate are different facts."""
    state = attempt["state"]
    if state == "accepted":
        return None
    if state in {"running", "fenced", "finalizing"}:
        return "current_queue_owner"
    if state in {"blocked", "retryable"}:
        failure = attempt.get("failure") or {}
        return (
            "deterministic_repair_required"
            if failure.get("kind") == "deterministic_execution"
            else "explicit_repair_required"
        )
    return "terminal_review_required"


def cohort_progress(
    plan: dict,
    attempts: Sequence[dict],
    *,
    sources: Sequence[dict] = (),
    now: float | None = None,
    historical: dict | None = None,
) -> dict:
    """Read-only full-cohort projection; never extends an immutable claim queue.

    Optional batch sources enrich old queue plans without rewriting their hashes.
    AcceptedIndex and current Ledger remain the only acceptance authorities.
    Historical owner states are recorded evidence, never live telemetry.
    """
    import time

    from robotactile.batch_records import merge_batch_sources

    now = time.time() if now is None else now
    if historical is not None:
        # Parsed once at startup. This is presentation data, never scheduling input.
        rows = deepcopy(historical["groups"])
        by_key = {GroupKey(**r["key"]): r for r in rows}
        for attempt in attempts:
            binding = attempt["binding"]
            if not isinstance(binding, ExecutionBinding):
                binding = ExecutionBinding.from_dict(binding)
            row = by_key[binding.key]
            if row["state"] == "accepted":
                raise ValueError("current queue overlaps historical accepted group")
            row.update(
                state=attempt["state"],
                evidence_scope="current_ledger",
                attempt_id=attempt["id"],
                failure=attempt["failure"],
                recovery_blocker=_current_recovery_blocker(attempt),
            )
        return _cohort_counts(
            rows,
            [
                {
                    **s,
                    "age_s": max(0, now - s["captured_at_unix"])
                    if isinstance(s.get("captured_at_unix"), (int, float))
                    else None,
                }
                for s in historical["historical_sources"]
            ],
        )
    by_protocol: dict[str, list[dict]] = {}
    for source in sources:
        identity = FrozenProtocol.from_dict(source["protocol"]).sha256
        by_protocol.setdefault(identity, []).append(source)
    identities = {
        FrozenProtocol.from_dict(c["protocol"]).sha256 for c in plan["contexts"]
    }
    if set(by_protocol) - identities:
        raise ValueError("foreign cohort evidence protocol")
    current = {}
    for attempt in attempts:
        binding = attempt["binding"]
        if not isinstance(binding, ExecutionBinding):
            binding = ExecutionBinding.from_dict(binding)
        if binding.key in current:
            raise ValueError("duplicate current queue group")
        current[binding.key] = attempt
    queued = {GroupKey(**g["key"]) for g in plan["groups"]}
    rows, provenance = [], []
    for context in plan["contexts"]:
        protocol = FrozenProtocol.from_dict(context["protocol"])
        descriptor = context.get("historical_accepted")
        accepted = set()
        if descriptor:
            index = AcceptedIndex.from_dict(
                descriptor["index"], expected_sha256=descriptor["sha256"]
            )
            accepted = set(protocol.group_keys()) - set(
                index.pending(protocol.group_keys())
            )
        evidence = context.get(
            "cohort_evidence",
            {
                "sources": descriptor["index"].get("source", {}).get("sources", [])
                if descriptor
                else [],
                "groups": [],
            },
        )
        if protocol.sha256 in by_protocol:
            records = merge_batch_sources(by_protocol[protocol.sha256])
            combined = _union_accepted(descriptor, records["accepted_index"])
            extra_index = AcceptedIndex.from_dict(
                combined["index"],
                expected_sha256=combined["sha256"],
            )
            accepted |= set(protocol.group_keys()) - set(
                extra_index.pending(protocol.group_keys())
            )
            evidence = _cohort_evidence(records, {})
        history = {GroupKey(**r["key"]): r for r in evidence["groups"]}
        if set(history) - set(protocol.group_keys()):
            raise ValueError("foreign cohort evidence group")
        for source in evidence["sources"]:
            timestamp = source.get("captured_at_unix")
            provenance.append(
                {
                    **source,
                    "evidence_scope": "historical_recorded",
                    "age_s": max(0, now - timestamp)
                    if isinstance(timestamp, (int, float))
                    else None,
                }
            )
        for key in protocol.group_keys():
            old, live = history.get(key, {}), current.get(key)
            state, scope = "unknown", "no_recorded_evidence"
            if key in accepted:
                if live is not None:
                    raise ValueError("current queue overlaps historical accepted group")
                state, scope = "accepted", "historical_recorded"
            elif live is not None:
                state, scope = live["state"], "current_ledger"
            elif old:
                state, scope = old["recorded_state"], "historical_recorded"
                if state in {"running", "fenced", "finalizing"}:
                    state = "historical_unresolved"
            elif key in queued:
                state, scope = "pending", "current_queue"
            rows.append(
                {
                    "key": asdict(key),
                    "state": state,
                    "evidence_scope": scope,
                    "queued": key in queued,
                    "attempt_id": live["id"] if live else old.get("attempt_id"),
                    "failure": live["failure"] if live else old.get("failure"),
                    "recovery_blocker": None
                    if state == "accepted"
                    else _current_recovery_blocker(live)
                    if live
                    else old.get(
                        "recovery_blocker",
                        "not_selected" if key not in queued else None,
                    ),
                    "recorded_state": old.get("recorded_state"),
                }
            )
    if set(current) - {GroupKey(**r["key"]) for r in rows}:
        raise ValueError("foreign current cohort group")
    return _cohort_counts(rows, provenance)


def _cohort_counts(rows: list[dict], provenance: list[dict]) -> dict:
    from collections import Counter

    states = dict(Counter(r["state"] for r in rows))
    return {
        "target_groups": len(rows),
        "accepted_groups": states.get("accepted", 0),
        "missing_groups": len(rows) - states.get("accepted", 0),
        "complete": states.get("accepted", 0) == len(rows),
        "group_states": states,
        "recovery_blockers": dict(
            Counter(r["recovery_blocker"] for r in rows if r["recovery_blocker"])
        ),
        "failure_codes": dict(
            Counter(
                r["failure"]["code"]
                for r in rows
                if r["state"] != "accepted" and r["failure"]
            )
        ),
        "groups": rows,
        "historical_sources": provenance,
        "acceptance_scope": "delivery_and_recorded_task_facts",
        "automatic_retry": False,
    }


def build_shared_queue(
    node_plans: Sequence[Mapping[str, Any]],
    *,
    lineage: str,
    accepted_indices: Sequence[AcceptedIndex] = (),
    selected: Sequence[GroupKey] | None = None,
    sources: Sequence[dict] = (),
    fresh: bool = False,
    repaired_attempts: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """Decode prepared plans into unplaced group specifications, without writes.

    The input plans are templates for a *new*, explicit execution lineage. Old
    plans/bindings remain immutable. Only eligible, never-claimed placements or
    explicitly approved cleaned failures belong here; historical accepted keys
    are subtracted by exact protocol identity, never copied into the new Ledger.
    Tasks may keep distinct frozen protocols while sharing one node controller.
    """
    from robotactile.batch_records import merge_batch_sources
    from robotactile.coordinator import SCHEMA
    from robotactile.qualification_runtime import supervised_protocol

    lineage = execution_lineage(lineage)
    if not sources and not fresh:
        raise ValueError(
            "resume requires old batch sources; explicitly declare fresh only for never-launched plans"
        )
    if sources and fresh:
        raise ValueError("fresh and historical sources are mutually exclusive")
    nodes, contexts, groups = {}, {}, {}
    descriptors = {
        i.document["protocol_sha256"]: i.descriptor for i in accepted_indices
    }
    if len(descriptors) != len(accepted_indices):
        raise ValueError("one merged accepted index per original protocol required")
    infrastructure_fields = {
        "node_id",
        "node_state",
        "controller_state",
        "exchange_dir",
        "artifact_store",
        "limits",
        "retry",
        "poll_s",
        "max_files",
        "max_bytes",
        "storage_budget",
        "validator",
        "validator_sha256",
    }
    optional_fields = {
        "executor_backend",
        "probe_python",
        "probe_user",
        "publication_workers",
    }
    profile_fields = {
        "runner_path",
        "source_sha256",
        "environment_sha256",
        "adapter_sha256",
    }
    for plan in node_plans:
        protocol = supervised_protocol(plan)
        node_id = plan["node_id"]
        definition = {field: deepcopy(plan[field]) for field in infrastructure_fields}
        definition.update(
            {field: deepcopy(plan[field]) for field in optional_fields if field in plan}
        )
        definition["lanes"] = []
        if node_id not in nodes:
            nodes[node_id] = definition
        elif {k: v for k, v in nodes[node_id].items() if k != "lanes"} != {
            k: v for k, v in definition.items() if k != "lanes"
        }:
            raise ValueError(
                "one infrastructure/validator/retry configuration per physical node required"
            )
        context = contexts.setdefault(
            protocol.sha256, {"protocol": protocol.document, "profiles": {}}
        )
        if protocol.sha256 in descriptors:
            context["historical_accepted"] = descriptors[protocol.sha256]
        for raw in plan["jobs"]:
            job = Job(**{**raw, "binding": ExecutionBinding.from_dict(raw["binding"])})
            binding = job.binding
            if binding.key not in protocol.group_keys() or binding.host != node_id:
                raise ValueError("foreign job template")
            profile = {
                "binding_defaults": {
                    field: getattr(binding, field) for field in profile_fields
                },
                "factory": job.factory,
                "factory_sha256": job.factory_sha256,
                "user": job.user,
            }
            if context["profiles"].setdefault(node_id, profile) != profile:
                raise ValueError(
                    "node/protocol factory and execution source must be unambiguous"
                )
            lane = {"gpu": binding.gpu, "gpu_uuid": job.gpu_uuid}
            if lane not in nodes[node_id]["lanes"]:
                nodes[node_id]["lanes"].append(lane)
            groups[binding.key] = {
                "key": asdict(binding.key),
                "attempt_id": f"{lineage}-{binding.key.token[:20]}-a1",
            }
    if not contexts or set(descriptors) - contexts.keys():
        raise ValueError("empty/foreign protocol catalog")
    for node in nodes.values():
        node["handoff_sources"] = []
    source_protocols = {}
    for source in sources:
        identity = FrozenProtocol.from_dict(source["protocol"]).sha256
        if identity not in contexts:
            raise ValueError("foreign historical source protocol")
        source_protocols.setdefault(identity, []).append(source)
        node_id = source["plan"]["node_id"]
        if node_id not in nodes:
            raise ValueError("historical node is absent from pool")
        descriptor = {
            "plan": source["source"]["plan"],
            "ledger": source["source"]["ledger"],
            "plan_sha256": source["source"]["plan_sha256"],
            "controller_state": source["plan"]["controller_state"],
        }
        if descriptor not in nodes[node_id]["handoff_sources"]:
            nodes[node_id]["handoff_sources"].append(descriptor)
    for identity, snapshots in source_protocols.items():
        records = merge_batch_sources(snapshots)
        # The complete old index is authoritative for scheduling exclusion.
        supplemental = descriptors.get(identity)
        supplemental_keys = set()
        if supplemental:
            protocol = FrozenProtocol.from_dict(contexts[identity]["protocol"])
            supplemental_index = AcceptedIndex.from_dict(
                supplemental["index"], expected_sha256=supplemental["sha256"]
            )
            supplemental_keys = set(protocol.group_keys()) - set(
                supplemental_index.pending(protocol.group_keys())
            )
        for attempt in records["attempts"]:
            if (
                attempt["state"] in {"running", "fenced", "finalizing"}
                and ExecutionBinding.from_dict(attempt["binding"]).key
                in supplemental_keys
            ):
                raise ValueError(
                    "supplemental accepted index conflicts with unresolved original owner"
                )
        descriptor = _union_accepted(supplemental, records["accepted_index"])
        contexts[identity]["historical_accepted"] = descriptor
        contexts[identity]["cohort_evidence"] = _cohort_evidence(
            records, repaired_attempts or {}
        )
        descriptors[identity] = descriptor
        history = {}
        for attempt in records["attempts"]:
            key = ExecutionBinding.from_dict(attempt["binding"]).key
            history.setdefault(key, []).append(attempt)
        for key, attempts in history.items():
            latest = max(attempts, key=lambda a: (a["updated"], a["id"]))
            if any(a["state"] in {"running", "fenced", "finalizing"} for a in attempts):
                groups.pop(key, None)
                continue
            if latest["accepted"]:
                continue  # Subtracted through the exact-protocol index below.
            reason = (repaired_attempts or {}).get(latest["id"])
            eligible = _recovery_blocker(attempts, reason) is None
            if not eligible:
                groups.pop(key, None)
            else:
                groups[key]["recovery"] = {
                    "previous_attempt_id": latest["id"],
                    "reason": reason,
                }
    if selected is not None:
        chosen = set(selected)
        if len(chosen) != len(selected) or chosen - groups.keys():
            raise ValueError(
                "selected queue groups must be a unique original cohort subset"
            )
        groups = {k: v for k, v in groups.items() if k in chosen}
    for identity, descriptor in descriptors.items():
        protocol = FrozenProtocol.from_dict(contexts[identity]["protocol"])
        index = AcceptedIndex.from_dict(
            descriptor["index"], expected_sha256=descriptor["sha256"]
        )
        excluded = set(protocol.group_keys()) - set(
            index.pending(protocol.group_keys())
        )
        groups = {k: v for k, v in groups.items() if k not in excluded}
    if not groups:
        raise ValueError("no pending queue groups; do not launch an empty campaign")
    # Historical exclusion uses the full lineage above. Writer handoff only
    # owns protocols actually transferred into this queue: an unrelated old
    # task may keep running under the same physical NodeSupervisor.
    handed_protocols = {key.protocol_sha256 for key in groups}
    handed_paths = {
        source["source"]["plan"]
        for identity, snapshots in source_protocols.items()
        if identity in handed_protocols
        for source in snapshots
    }
    for node in nodes.values():
        node["handoff_sources"] = [
            source
            for source in node["handoff_sources"]
            if source["plan"] in handed_paths
        ]
    return {
        "schema": SCHEMA,
        "lineage": lineage,
        "nodes": nodes,
        "contexts": list(contexts.values()),
        "groups": list(groups.values()),
    }


def build_batch_fleet(
    config: dict, *, accepted_index: AcceptedIndex | None = None
) -> dict:
    """Partition the exact frozen pending cohort over explicitly compatible GPUs.

    This pure preparation API neither deploys nor starts controllers. Model
    profiles supply pinned factories/bindings; node profiles supply existing
    infrastructure and fleet deployment fields. It does not invent experiments.
    """
    from robotactile.fleet import build_fleet_plan

    if config.get("schema") != "robotactile.batch-config.v1":
        raise ValueError("batch-config schema required")
    if set(config) - {
        "schema",
        "protocol",
        "lineage",
        "nodes",
        "poll_s",
        "command_timeout_s",
    }:
        raise ValueError("unsupported batch configuration fields")
    protocol = FrozenProtocol.from_dict(config["protocol"])
    lineage = execution_lineage(config["lineage"])
    tier = protocol.document["evidence_tier"]
    builder = {
        "engineering": build_engineering_supervised_plan,
        "live": build_live_supervised_plan,
    }.get(tier)
    if builder is None:
        raise ValueError(
            "batch planning supports existing engineering/live execution only"
        )
    cohort = protocol.group_keys()
    pending = cohort if accepted_index is None else accepted_index.pending(cohort)
    profiles = config["nodes"]
    if not isinstance(profiles, list) or not profiles:
        raise ValueError("at least one node profile required")
    lanes, allocations, seen_nodes, seen_gpus = [], [[] for _ in profiles], set(), set()
    for index, node in enumerate(profiles):
        if set(node) != {"infrastructure", "models", "gpus", "deployment"}:
            raise ValueError("node needs infrastructure/models/gpus/deployment")
        node_id = node["infrastructure"]["node_id"]
        if node_id in seen_nodes:
            raise ValueError("duplicate node_id")
        seen_nodes.add(node_id)
        if not isinstance(node["models"], dict) or not node["models"]:
            raise ValueError("explicit model profiles required")
        for profile in node["models"].values():
            if set(profile) != {"binding_defaults", "factory", "factory_sha256"}:
                raise ValueError("model needs binding_defaults/factory/factory_sha256")
        if not isinstance(node["gpus"], list) or not node["gpus"]:
            raise ValueError("explicit GPU lanes required")
        indices = set()
        for gpu in node["gpus"]:
            if (
                set(gpu) != {"gpu", "gpu_uuid"}
                or type(gpu["gpu"]) is not int
                or gpu["gpu"] < 0
            ):
                raise ValueError("GPU lane needs nonnegative index and UUID")
            if gpu["gpu_uuid"] in seen_gpus or gpu["gpu"] in indices:
                raise ValueError("duplicate GPU lane or UUID")
            seen_gpus.add(gpu["gpu_uuid"])
            indices.add(gpu["gpu"])
            lanes.append({"node": index, **gpu, "count": 0})
    for key in pending:
        compatible = [
            lane for lane in lanes if key.model in profiles[lane["node"]]["models"]
        ]
        if not compatible:
            raise ValueError(f"no configured node supports model {key.model}")
        lane = min(compatible, key=lambda item: item["count"])
        lane["count"] += 1
        allocations[lane["node"]].append(
            {
                "model": key.model,
                "task": key.task,
                "seed": key.seed,
                "attempt_id": f"{lineage}-{key.token[:20]}-a1",
                "gpu": lane["gpu"],
                "gpu_uuid": lane["gpu_uuid"],
            }
        )
    nodes = []
    for node, placements in zip(profiles, allocations, strict=True):
        if not placements:
            continue
        plans = []
        for model, profile in node["models"].items():
            selected = [p for p in placements if p["model"] == model]
            if selected:
                if (
                    profile["factory"]
                    == "robotactile.qualification_runtime:CleanRuntime"
                ):
                    part = build_clean_supervised_plan(
                        protocol,
                        infrastructure=node["infrastructure"],
                        placements=selected,
                        binding_defaults=profile["binding_defaults"],
                    )
                    if part["jobs"][0]["factory_sha256"] != profile["factory_sha256"]:
                        raise ValueError(
                            "CleanRuntime differs from its configured source identity"
                        )
                else:
                    part = builder(
                        protocol,
                        infrastructure=node["infrastructure"],
                        placements=selected,
                        **profile,
                    )
                plans.append(part)
        plan = plans[0]
        plan["jobs"] = [job for part in plans for job in part["jobs"]]
        if accepted_index is not None:
            plan["historical_accepted"] = accepted_index.descriptor
        nodes.append({**deepcopy(node["deployment"]), "plan": plan})
    fleet = (
        build_fleet_plan(
            nodes,
            poll_s=config.get("poll_s", 2),
            command_timeout_s=config.get("command_timeout_s", 120),
        )
        if nodes
        else None
    )
    return {
        "schema": "robotactile.batch-bundle.v1",
        "lineage": lineage,
        "protocol_sha256": protocol.sha256,
        "fleet": fleet,
        "summary": {
            "cohort_groups": len(cohort),
            "historical_excluded": len(cohort) - len(pending),
            "planned_groups": len(pending),
            "planned_conditions": len(pending) * len(protocol.document["conditions"]),
            "active_nodes": len(nodes),
            "state": "prepared" if nodes else "no_work",
            "launches_performed": 0,
            "formal_results_added": 0,
        },
    }


def build_clean_supervised_plan(
    protocol: FrozenProtocol,
    *,
    infrastructure: Mapping[str, Any],
    placements: Sequence[Mapping[str, Any]],
    binding_defaults: Mapping[str, Any],
) -> dict[str, Any]:
    """Expand explicit placements, without launching, writing or changing semantics.

    Infrastructure supplies the existing supervised-plan fields except schema,
    protocol, jobs and validator identity. Binding defaults supply host,
    runner_path, source_sha256, environment_sha256, adapter_sha256 and optionally
    user. Each placement supplies exactly model, task, seed, attempt_id, gpu and
    gpu_uuid. A nonempty explicit cohort subset is allowed; no missing groups,
    retries, seeds or GPU assignments are generated. Resume the saved output.
    """
    clean_cases(protocol)
    return _build_plan(
        protocol,
        infrastructure=infrastructure,
        placements=placements,
        binding_defaults=binding_defaults,
        factory="robotactile.qualification_runtime:CleanRuntime",
        factory_sha256=hashlib.sha256(
            Path(qualification_runtime.__file__).read_bytes()
        ).hexdigest(),
        validator="robotactile.qualification_runtime:validate_clean_attempt",
    )


def build_engineering_supervised_plan(
    protocol: FrozenProtocol,
    *,
    infrastructure: Mapping[str, Any],
    placements: Sequence[Mapping[str, Any]],
    binding_defaults: Mapping[str, Any],
    factory: str,
    factory_sha256: str,
) -> dict[str, Any]:
    """Expand an explicit multi-condition engineering plan, without launching.

    The source-bound factory implements GroupRuntime(protocol, binding). It only
    assembles fresh EpisodeSpec objects; the public engine owns all conditions.
    Placement/binding fields are identical to build_clean_supervised_plan.
    No fault, seed, evidence requirement or accepted attempt is changed.
    """
    engineering_protocol(protocol)
    return _build_plan(
        protocol,
        infrastructure=infrastructure,
        placements=placements,
        binding_defaults=binding_defaults,
        factory=factory,
        factory_sha256=factory_sha256,
        validator="robotactile.qualification_runtime:validate_engineering_attempt",
    )


def build_live_supervised_plan(
    protocol: FrozenProtocol,
    *,
    infrastructure: Mapping[str, Any],
    placements: Sequence[Mapping[str, Any]],
    binding_defaults: Mapping[str, Any],
    factory: str,
    factory_sha256: str,
    accepted_index: AcceptedIndex | None = None,
) -> dict[str, Any]:
    """Plan live execution with recorded-fact acceptance, not world-truth scoring.

    Exclusion only subtracts jobs from the exact same frozen protocol. It does
    not shorten the cohort, import ledger rows or relabel engineering evidence.
    A fully excluded placement set returns an explicit zero-job plan.
    """
    live_protocol(protocol)
    plan = _build_plan(
        protocol,
        infrastructure=infrastructure,
        placements=placements,
        binding_defaults=binding_defaults,
        factory=factory,
        factory_sha256=factory_sha256,
        validator="robotactile.qualification_runtime:validate_live_attempt",
    )
    if accepted_index is not None:
        pending = set(accepted_index.pending(protocol.group_keys()))
        plan["jobs"] = [
            job for job in plan["jobs"] if GroupKey(**job["binding"]["key"]) in pending
        ]
        plan["historical_accepted"] = accepted_index.descriptor
    return plan


def _build_plan(
    protocol: FrozenProtocol,
    *,
    infrastructure: Mapping[str, Any],
    placements: Sequence[Mapping[str, Any]],
    binding_defaults: Mapping[str, Any],
    factory: str,
    factory_sha256: str,
    validator: str,
) -> dict[str, Any]:
    required = {
        "controller_state",
        "node_state",
        "node_id",
        "exchange_dir",
        "artifact_store",
        "limits",
        "max_files",
        "max_bytes",
        "storage_budget",
        "retry",
        "poll_s",
    }
    allowed = required | {
        "executor_backend",
        "probe_python",
        "probe_user",
        "publication_workers",
    }
    if not required <= infrastructure.keys() or infrastructure.keys() - allowed:
        raise ValueError("infrastructure fields are missing or unsupported")
    fields = {
        "host",
        "runner_path",
        "source_sha256",
        "environment_sha256",
        "adapter_sha256",
    }
    if not fields <= binding_defaults.keys() or binding_defaults.keys() - fields - {
        "user"
    }:
        raise ValueError("binding defaults are missing or unsupported")
    if not placements:
        raise ValueError("at least one explicit placement is required")
    module_sha256 = hashlib.sha256(
        Path(qualification_runtime.__file__).read_bytes()
    ).hexdigest()
    placement_fields = {"model", "task", "seed", "attempt_id", "gpu", "gpu_uuid"}
    cohort = set(protocol.group_keys())
    attempts: set[str] = set()
    gpu_indices: dict[str, int] = {}
    gpu_uuids: dict[int, str] = {}
    jobs = []
    for placement in placements:
        if placement.keys() != placement_fields:
            raise ValueError("placement fields are missing or unsupported")
        key = GroupKey(
            protocol.sha256, placement["model"], placement["task"], placement["seed"]
        )
        if key not in cohort:
            raise ValueError("placement is outside the frozen cohort")
        attempt = placement["attempt_id"]
        if not isinstance(attempt, str) or not attempt or attempt in attempts:
            raise ValueError("attempt IDs must be nonempty unique strings")
        attempts.add(attempt)
        binding = ExecutionBinding(
            key=key,
            attempt_id=attempt,
            gpu=placement["gpu"],
            output_uri=str(
                Path(infrastructure["exchange_dir"])
                / "staging"
                / content_hash(attempt)
                / "output"
            ),
            **{field: binding_defaults[field] for field in fields},
        )
        job = Job(
            binding=binding,
            gpu_uuid=placement["gpu_uuid"],
            factory=factory,
            factory_sha256=factory_sha256,
            user=binding_defaults.get("user"),
        )
        if (
            gpu_indices.setdefault(job.gpu_uuid, binding.gpu) != binding.gpu
            or gpu_uuids.setdefault(binding.gpu, job.gpu_uuid) != job.gpu_uuid
        ):
            raise ValueError("GPU UUID and lane index must have a one-to-one mapping")
        jobs.append(asdict(job))
    return {
        **deepcopy(dict(infrastructure)),
        "schema": "robotactile.supervised-plan.v1",
        "protocol": protocol.document,
        "jobs": jobs,
        "validator": validator,
        "validator_sha256": module_sha256,
    }
