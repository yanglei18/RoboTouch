"""Read-only exclusion of explicitly trusted historical accepted groups.

An index is a pinned scheduling input, NOT a publication or scientific validator.
It never populates a ledger, rewrites a protocol or maps legacy protocol hashes.
"""

from __future__ import annotations

import json
from copy import deepcopy
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Iterable

from robotactile.artifacts import read_json
from robotactile.protocol import GroupKey, canonical_json, content_hash, require_sha256


@dataclass(frozen=True)
class AcceptedIndex:
    canonical: str

    def __post_init__(self) -> None:
        doc = self.document
        if doc.get("schema") != "robotactile.accepted-index.v1":
            raise ValueError("unknown accepted-index schema")
        require_sha256(doc["protocol_sha256"])
        if not isinstance(doc.get("source"), dict) or not doc["source"]:
            raise ValueError("accepted index needs explicit source provenance")
        if not isinstance(doc.get("groups"), list):
            raise ValueError("accepted groups must be a list")
        seen = set()
        for row in doc["groups"]:
            key = GroupKey(
                doc["protocol_sha256"], row["model"], row["task"], row["seed"]
            )
            if key in seen:
                raise ValueError("duplicate historical accepted group")
            seen.add(key)
            require_sha256(row["artifact_sha256"])
            if not isinstance(row.get("artifact_uri"), str) or not row["artifact_uri"]:
                raise ValueError("historical accepted artifact URI required")

    @classmethod
    def from_dict(cls, document: dict, *, expected_sha256: str) -> AcceptedIndex:
        require_sha256(expected_sha256)
        if content_hash(document) != expected_sha256:
            raise ValueError("accepted index differs from its pinned identity")
        return cls(canonical_json(document))

    @classmethod
    def read(cls, path: Path, *, expected_sha256: str) -> AcceptedIndex:
        return cls.from_dict(read_json(path), expected_sha256=expected_sha256)

    @property
    def document(self) -> dict:
        return json.loads(self.canonical)

    @property
    def descriptor(self) -> dict:
        return {"index": self.document, "sha256": content_hash(self.document)}

    def pending(self, cohort: Iterable[GroupKey]) -> tuple[GroupKey, ...]:
        keys = tuple(cohort)
        doc = self.document
        if not keys or any(k.protocol_sha256 != doc["protocol_sha256"] for k in keys):
            raise ValueError(
                "historical exclusion requires the exact original protocol hash"
            )
        accepted = {
            GroupKey(doc["protocol_sha256"], r["model"], r["task"], r["seed"])
            for r in doc["groups"]
        }
        if not accepted <= set(keys):
            raise ValueError("historical accepted group is outside the frozen cohort")
        return tuple(k for k in keys if k not in accepted)

    def report(self, cohort: Iterable[GroupKey]) -> dict:
        keys = tuple(cohort)
        pending = self.pending(keys)
        return {
            "cohort_groups": len(keys),
            "historical_excluded": len(keys) - len(pending),
            "pending_groups": [asdict(k) for k in pending],
            "accepted_index_sha256": self.descriptor["sha256"],
            "new_ledger_accepted_written": 0,
            "formal_results_added": 0,
            "scope": "trusted historical metadata exclusion; not scientific revalidation",
        }


def plan_accepted_index(config: dict) -> AcceptedIndex | None:
    """Recheck saved plan identity and exclusion before any launch or SSH call."""
    value = config.get("historical_accepted")
    if value is None:
        return None
    from robotactile.protocol import FrozenProtocol

    index = AcceptedIndex.from_dict(value["index"], expected_sha256=value["sha256"])
    pending = set(
        index.pending(FrozenProtocol.from_dict(config["protocol"]).group_keys())
    )
    if any(GroupKey(**job["binding"]["key"]) not in pending for job in config["jobs"]):
        raise ValueError("plan contains a historical accepted or foreign group")
    return index


def build_recovery_fleet(records: dict, config: dict) -> dict:
    """Prepare explicit failed *whole groups*, never retry until task success.

    Sources must include every controller/continuation in this execution
    lineage. These are trusted snapshots, not live locks. At launch the existing
    NodeSupervisor still owns fresh admission and cleanup checks.
    """
    from robotactile.controller import Job
    from robotactile.fleet import build_fleet_plan, validate_fleet
    from robotactile.planning import execution_lineage
    from robotactile.protocol import FrozenProtocol
    from robotactile.results import CleanupReceipt, ExecutionBinding, Failure

    if (
        records.get("schema") != "robotactile.batch-records.v1"
        or config.get("schema") != "robotactile.batch-recovery.v1"
    ):
        raise ValueError("merged batch records and batch-recovery schemas required")
    if set(config) - {
        "schema",
        "fleet",
        "lineage",
        "attempt_ids",
        "reason",
        "destinations",
        "max_additional_attempts",
    }:
        raise ValueError("unsupported recovery fields")
    protocol = FrozenProtocol.from_dict(records["protocol"])
    if validate_fleet(config["fleet"]).sha256 != protocol.sha256:
        raise ValueError("recovery must keep the exact frozen protocol")
    lineage = execution_lineage(config["lineage"])
    if not isinstance(config["reason"], str) or not config["reason"].strip():
        raise ValueError("explicit repair/recovery reason required")
    maximum = config.get("max_additional_attempts", 2)
    if type(maximum) is not int or not 1 <= maximum <= 2:
        raise ValueError("recovery permits at most two additional attempts")
    requested = config["attempt_ids"]
    if (
        not isinstance(requested, list)
        or not requested
        or len(set(requested)) != len(requested)
    ):
        raise ValueError("select unique failed attempt IDs")
    attempts = {a["id"]: a for a in records["attempts"]}
    index = AcceptedIndex.from_dict(
        records["accepted_index"]["index"],
        expected_sha256=records["accepted_index"]["sha256"],
    )
    pending = set(index.pending(protocol.group_keys()))
    original_nodes = {
        node["plan"]["node_id"]: node for node in config["fleet"]["nodes"]
    }
    source_hashes = {source["plan_sha256"] for source in records["sources"]}
    replacements, changes = {}, []
    for attempt_id in requested:
        if attempt_id not in attempts:
            raise ValueError("selected attempt is absent from sources")
        previous = attempts[attempt_id]
        binding = ExecutionBinding.from_dict(previous["binding"])
        history = sorted(
            [
                a
                for a in attempts.values()
                if ExecutionBinding.from_dict(a["binding"]).key == binding.key
            ],
            key=lambda a: (a["updated"], a["id"]),
        )
        if previous["accepted"] or binding.key not in pending:
            raise ValueError("accepted groups must never be replayed")
        if any(a["state"] in {"running", "fenced", "finalizing"} for a in history):
            raise ValueError("group still has an active/fenced owner")
        latest = max(history, key=lambda a: (a["updated"], a["id"]))
        if (
            latest["id"] != attempt_id
            or previous["state"] not in {"blocked", "retryable"}
            or previous["failure"] is None
        ):
            raise ValueError(
                "select the latest terminal failed attempt, not a model outcome"
            )
        if len(history) >= maximum + 1:
            raise ValueError("whole-group recovery attempt budget exhausted")
        failures = [
            Failure.from_dict(a["failure"]) for a in history if a["failure"] is not None
        ]
        if len(failures) >= 2 and (failures[-1].kind, failures[-1].code) == (
            failures[-2].kind,
            failures[-2].code,
        ):
            raise ValueError(
                "repeated typed failure; stop and resolve the cause before another lineage"
            )
        if previous["receipt"] is None:
            raise ValueError("verified old-attempt cleanup required")
        receipt = CleanupReceipt.from_dict(previous["receipt"])
        node_id = previous["source_node_id"]
        if (
            not receipt.verified
            or receipt.gpu_healthy is not True
            or receipt.owner.binding_sha256 != binding.sha256
            or receipt.owner.node_id != node_id
            or receipt.owner.gpu_uuid != previous["job"]["gpu_uuid"]
        ):
            raise ValueError("old attempt has not released its exact healthy GPU owner")
        if node_id not in original_nodes:
            raise ValueError("original node deployment required")
        original = original_nodes[node_id]
        old_plan = original["plan"]
        if (
            content_hash(old_plan) not in source_hashes
            or previous["job"] not in old_plan["jobs"]
        ):
            raise ValueError("deployment does not match the original source plan")
        destination = config["destinations"][node_id]
        if set(destination) != {"root", "control_dir"}:
            raise ValueError("destination needs new root/control_dir only")
        root, control = Path(destination["root"]), Path(destination["control_dir"])
        if (
            not root.is_absolute()
            or not control.is_absolute()
            or ".." in root.parts + control.parts
        ):
            raise ValueError("recovery paths must be absolute and normalized")
        for old_path in [
            old_plan[k]
            for k in (
                "controller_state",
                "exchange_dir",
                "artifact_store",
                "node_state",
            )
        ] + [original.get("control_dir", old_plan["controller_state"])]:
            old = Path(old_path)
            if any(
                path == old or path in old.parents or old in path.parents
                for path in (root, control)
            ):
                raise ValueError(
                    "recovery paths must not overlap existing state/output"
                )
        if node_id not in replacements:
            node = deepcopy(original)
            plan = node["plan"]
            for field in ("controller_state", "exchange_dir", "artifact_store"):
                plan[field] = str(root / field)
            plan.update(jobs=[], historical_accepted=index.descriptor)
            node.update(plan_path=str(root / "plan.json"), control_dir=str(control))
            replacements[node_id] = node
        plan = replacements[node_id]["plan"]
        new_id = f"{lineage}-{binding.key.token[:20]}-a{len(history) + 1}"
        if new_id in attempts:
            raise ValueError("continuation attempt ID already exists")
        new_binding = {
            **asdict(binding),
            "attempt_id": new_id,
            "output_uri": str(
                Path(plan["exchange_dir"]) / "staging" / content_hash(new_id) / "output"
            ),
        }
        job = deepcopy(previous["job"])
        job["binding"] = asdict(ExecutionBinding.from_dict(new_binding))
        Job(**{**job, "binding": ExecutionBinding.from_dict(job["binding"])})
        plan["jobs"].append(job)
        changes.append(
            {
                "previous_attempt_id": attempt_id,
                "new_attempt_id": new_id,
                "node_id": node_id,
                "previous_failure": previous["failure"],
                "previous_cleanup": previous["receipt"],
                "causal_recovery_count": len(history),
            }
        )
    for node in replacements.values():
        plan_accepted_index(node["plan"])
    fleet = build_fleet_plan(
        list(replacements.values()),
        poll_s=config["fleet"]["poll_s"],
        command_timeout_s=config["fleet"]["command_timeout_s"],
    )
    return {
        "schema": "robotactile.batch-bundle.v1",
        "lineage": lineage,
        "protocol_sha256": protocol.sha256,
        "fleet": fleet,
        "recovery": {
            "reason": config["reason"],
            "sources": records["sources"],
            "attempts": changes,
            "max_additional_attempts": maximum,
            "semantics_changed": [],
            "old_results_preserved": True,
        },
        "summary": {
            "planned_groups": len(changes),
            "historical_excluded": len(index.document["groups"]),
            "planned_conditions": len(changes) * len(protocol.document["conditions"]),
            "launches_performed": 0,
            "formal_results_added": 0,
            "state": "prepared",
        },
    }
