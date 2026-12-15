"""Offline, irreversible reservations of never-claimed Queue work.

The original coordinator must be stopped while creating a reservation. Remote
owners need not stop. There is deliberately no node-token administration API.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sqlite3
import stat
from dataclasses import asdict
from pathlib import Path

from robotactile.artifacts import (
    _json_regular,
    _json_unchanged,
    _unique,
    read_queue_document,
    write_json,
)
from robotactile.protocol import FrozenProtocol, GroupKey, content_hash

SCHEMA = "robotactile.scheduling-transfer.v1"
UPGRADE_SCHEMA = "robotactile.execution-profile-upgrade.v1"


def _read_upgrade_metadata(path: Path) -> dict:
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        before = _json_regular(stream.fileno())
        if (
            before.st_uid != os.geteuid()
            or stat.S_IMODE(before.st_mode) != 0o600
            or before.st_size > 65536
        ):
            raise ValueError("upgrade metadata must be owned, private and bounded")
        payload = stream.read(65537)
        after = _json_regular(stream.fileno())
        if (
            len(payload) > 65536
            or after.st_uid != os.geteuid()
            or not _json_unchanged(before, after)
        ):
            raise ValueError("upgrade metadata changed while reading")
    document = json.loads(payload, object_pairs_hook=_unique)
    if not isinstance(document, dict):
        raise ValueError("upgrade metadata must be an object")
    return document


def _execution_upgrade_document(plan: dict, target_state: Path, profiles: dict) -> dict:
    descriptor = _descriptor(plan)
    if target_state.resolve() != Path(descriptor["target_state"]).resolve():
        raise ValueError("upgrade state differs from transfer reservation")
    if not isinstance(profiles, dict) or not profiles:
        raise ValueError("nonempty exact execution profiles required")
    contexts = {
        FrozenProtocol.from_dict(context["protocol"]).sha256: context
        for context in plan["contexts"]
    }
    old_sources = {}
    for identity, nodes in profiles.items():
        if identity not in contexts or not isinstance(nodes, dict) or not nodes:
            raise ValueError("upgrade requires original protocol and nonempty nodes")
        old_sources[identity] = {}
        for node, overlay in nodes.items():
            if node not in contexts[identity]["profiles"] or node not in plan["nodes"]:
                raise ValueError("upgrade requires an original compatible node")
            if not isinstance(overlay, dict) or set(overlay) != {"binding_defaults"}:
                raise ValueError("upgrade permits only source_sha256")
            defaults = overlay["binding_defaults"]
            if not isinstance(defaults, dict) or set(defaults) != {"source_sha256"}:
                raise ValueError("upgrade permits only source_sha256")
            new_source = defaults["source_sha256"]
            old_source = contexts[identity]["profiles"][node]["binding_defaults"][
                "source_sha256"
            ]
            if (
                not isinstance(new_source, str)
                or re.fullmatch(r"[0-9a-f]{64}", new_source) is None
                or new_source == old_source
            ):
                raise ValueError("upgrade requires a distinct valid source SHA256")
            old_sources[identity][node] = old_source
    return {
        "schema": UPGRADE_SCHEMA,
        "queue_sha256": content_hash(plan),
        "transfer_id": descriptor["transfer_id"],
        "source_queue_sha256": descriptor["source_queue_sha256"],
        "target_state": str(target_state.resolve()),
        "original_sources": old_sources,
        "profiles": profiles,
        "profiles_sha256": content_hash(profiles),
    }


def authorize_execution_upgrade(target_state: Path, profiles: dict) -> dict:
    """Authorize a source-only overlay offline without changing queue or ledger."""
    from robotactile.control_state import _lock, _private

    target_state = Path(target_state)
    _private(target_state)
    with _lock(target_state / "batch-service.lock"), _lock(
        target_state / "coordinator.lock"
    ):
        plan = read_queue_document(target_state / "plan.json")
        verify_transfer(plan, target_state=target_state)
        document = _execution_upgrade_document(plan, target_state, profiles)
        admission = _read_upgrade_metadata(target_state / "operator-admission.json")
        paused = admission.get("paused_nodes")
        if (
            set(admission) != {"schema", "queue_sha256", "paused_nodes"}
            or admission["schema"] != "robotactile.operator-admission.v1"
            or admission["queue_sha256"] != content_hash(plan)
            or not isinstance(paused, dict)
            or any(
                node not in plan["nodes"]
                or not isinstance(reason, str)
                or not reason.strip()
                or len(reason) > 256
                for node, reason in paused.items()
            )
            or any(node not in paused for nodes in profiles.values() for node in nodes)
        ):
            raise ValueError("upgrade requires queue-bound admission pause for all nodes")
        path = target_state / "execution-profile-upgrade.json"
        try:
            existing = _read_upgrade_metadata(path)
        except FileNotFoundError:
            # The no-replace write also refuses a concurrent creation.
            if len((json.dumps(document, sort_keys=True) + "\n").encode()) > 65536:
                raise ValueError("execution upgrade authorization is too large")
            write_json(path, document)
        else:
            if existing != document:
                raise ValueError("execution upgrade authorization is immutable")
        return document


def verify_execution_upgrade(plan: dict, target_state: Path, profiles: dict) -> None:
    """Require an exact durable authorization for every nonempty overlay."""
    if not profiles:
        return
    target_state = Path(target_state)
    expected = _execution_upgrade_document(plan, target_state, profiles)
    actual = _read_upgrade_metadata(target_state / "execution-profile-upgrade.json")
    if actual != expected:
        raise ValueError("execution profiles differ from bound upgrade authorization")


def initialize(db: sqlite3.Connection) -> None:
    db.execute(
        "CREATE TABLE IF NOT EXISTS scheduling_transfers "
        "(id TEXT PRIMARY KEY, document TEXT NOT NULL)"
    )
    db.execute(
        "CREATE TABLE IF NOT EXISTS scheduling_transfer_groups "
        "(group_key TEXT PRIMARY KEY, transfer_id TEXT NOT NULL "
        "REFERENCES scheduling_transfers(id))"
    )


def transferred_keys(db: sqlite3.Connection) -> set[str]:
    return {
        row[0] for row in db.execute("SELECT group_key FROM scheduling_transfer_groups")
    }


def _descriptor(target: dict) -> dict:
    value = target.get("scheduling_transfer")
    if not isinstance(value, dict) or set(value) != {
        "source_state",
        "source_queue_sha256",
        "transfer_id",
        "target_state",
    }:
        raise ValueError("explicit scheduling transfer source identity required")
    if (
        not isinstance(value["transfer_id"], str)
        or not value["transfer_id"].strip()
        or not Path(value["source_state"]).is_absolute()
        or not Path(value["target_state"]).is_absolute()
        or Path(value["source_state"]).resolve()
        == Path(value["target_state"]).resolve()
    ):
        raise ValueError("absolute source state and nonempty transfer ID required")
    return value


def _scientific_context(context: dict) -> dict:
    return {key: value for key, value in context.items() if key != "profiles"}


def _profile_identity(profile: dict) -> dict:
    # Only these two binding fields identify host-specific execution locations.
    return {
        **profile,
        "binding_defaults": {
            key: value
            for key, value in profile["binding_defaults"].items()
            if key not in {"environment_sha256", "runner_path"}
        },
    }


def validate_target(source: dict, target: dict) -> list[GroupKey]:
    """Require a same-science, new-lineage subset; no inferred acceptance."""
    from robotactile.coordinator import validate_queue

    validate_queue(target)
    descriptor = _descriptor(target)
    if descriptor["source_queue_sha256"] != content_hash(source):
        raise ValueError("transfer source queue hash mismatch")
    if not target.get("lineage") or target["lineage"] == source["lineage"]:
        raise ValueError("transfer requires a distinct execution lineage")
    source_groups = {GroupKey(**row["key"]): row for row in source["groups"]}
    keys = [GroupKey(**row["key"]) for row in target["groups"]]
    if not keys or len(set(keys)) != len(keys) or set(keys) - source_groups.keys():
        raise ValueError("transfer requires an exact original cohort subset")
    for row in target["groups"]:
        key = GroupKey(**row["key"])
        if {name: value for name, value in row.items() if name != "attempt_id"} != {
            name: value
            for name, value in source_groups[key].items()
            if name != "attempt_id"
        }:
            raise ValueError("transfer must preserve frozen group declaration")
    contexts = {
        FrozenProtocol.from_dict(c["protocol"]).sha256: c for c in source["contexts"]
    }
    target_contexts = {
        FrozenProtocol.from_dict(c["protocol"]).sha256: c for c in target["contexts"]
    }
    if set(target_contexts) != {key.protocol_sha256 for key in keys}:
        raise ValueError("target contexts must exactly cover transferred groups")
    for identity, context in target_contexts.items():
        original = contexts[identity]
        if _scientific_context(context) != _scientific_context(original):
            raise ValueError("transfer changed frozen scientific context")
        allowed = [_profile_identity(p) for p in original["profiles"].values()]
        if any(
            _profile_identity(p) not in allowed for p in context["profiles"].values()
        ):
            raise ValueError("transfer changed model factory or scientific binding")
    return keys


def reserve_transfer(coordinator, target: dict) -> dict:
    """Reserve atomically under the already-held process lock and thread lock."""
    keys = validate_target(coordinator.plan, target)
    descriptor = _descriptor(target)
    if Path(descriptor["source_state"]).resolve() != coordinator.root.resolve():
        raise ValueError("transfer references another source state")
    receipt = {
        "schema": SCHEMA,
        "transfer_id": descriptor["transfer_id"],
        "source_state": str(coordinator.root.resolve()),
        "source_queue_sha256": content_hash(coordinator.plan),
        "source_cohort_sha256": content_hash(
            [r["key"] for r in coordinator.plan["groups"]]
        ),
        "target_queue_sha256": content_hash(target),
        "target_state": str(Path(descriptor["target_state"]).resolve()),
        "target_lineage": target["lineage"],
        "keys": [asdict(key) for key in keys],
    }
    with coordinator.lock:
        db = next(iter(coordinator.ledgers.values())).db
        with db:
            db.execute("BEGIN IMMEDIATE")
            existing = db.execute(
                "SELECT document FROM scheduling_transfers WHERE id=?",
                (receipt["transfer_id"],),
            ).fetchone()
            if existing:
                if json.loads(existing[0]) != receipt:
                    raise ValueError("transfer ID already binds another target")
                return receipt
            seen = {attempt["binding"].key for attempt in coordinator._attempts()}
            moved = transferred_keys(db)
            if any(key in seen or key.token in moved for key in keys):
                raise ValueError(
                    "only never-claimed, never-transferred groups may move"
                )
            db.execute(
                "INSERT INTO scheduling_transfers VALUES (?,?)",
                (receipt["transfer_id"], json.dumps(receipt, sort_keys=True)),
            )
            db.executemany(
                "INSERT INTO scheduling_transfer_groups VALUES (?,?)",
                [(key.token, receipt["transfer_id"]) for key in keys],
            )
    return receipt


def verify_transfer(
    target: dict, *, full: bool = True, target_state: Path | None = None
) -> dict:
    """Verify the immutable target against source authority, failing closed.

    Full verification binds the scientific context on startup. Every new claim
    rechecks the exact target hash and durable source reservation, even while
    the original coordinator is offline. A JSON receipt alone grants no rights.
    """
    descriptor = _descriptor(target)
    root = Path(descriptor["source_state"])
    if (
        target_state is not None
        and target_state.resolve() != Path(descriptor["target_state"]).resolve()
    ):
        raise ValueError("target coordinator state differs from transfer reservation")
    if full:
        source = read_queue_document(root / "plan.json")
        validate_target(source, target)
    db = sqlite3.connect(
        (root / "ledger.sqlite").resolve().as_uri() + "?mode=ro", uri=True
    )
    try:
        db.execute("BEGIN")
        row = db.execute(
            "SELECT document FROM scheduling_transfers WHERE id=?",
            (descriptor["transfer_id"],),
        ).fetchone()
        if row is None:
            raise ValueError("source has no durable scheduling transfer")
        receipt = json.loads(row[0])
        expected_keys = [row["key"] for row in target["groups"]]
        if (
            receipt.get("schema") != SCHEMA
            or receipt.get("source_state") != str(root.resolve())
            or receipt.get("source_queue_sha256") != descriptor["source_queue_sha256"]
            or receipt.get("target_queue_sha256") != content_hash(target)
            or receipt.get("target_state")
            != str(Path(descriptor["target_state"]).resolve())
            or receipt.get("target_lineage") != target["lineage"]
            or receipt.get("transfer_id") != descriptor["transfer_id"]
            or receipt.get("keys") != expected_keys
        ):
            raise ValueError("target differs from durable scheduling transfer")
        owned = {
            r[0]
            for r in db.execute(
                "SELECT group_key FROM scheduling_transfer_groups WHERE transfer_id=?",
                (descriptor["transfer_id"],),
            )
        }
        if owned != {GroupKey(**key).token for key in expected_keys}:
            raise ValueError("durable transfer group reservation is incomplete")
        if full and receipt["source_cohort_sha256"] != content_hash(
            [row["key"] for row in source["groups"]]
        ):
            raise ValueError("source cohort differs from transfer receipt")
        return receipt
    finally:
        db.close()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--target-plan", type=Path, required=True)
    parser.add_argument("--verify", action="store_true")
    args = parser.parse_args()
    target = read_queue_document(args.target_plan)
    receipt = verify_transfer(target) if args.verify else transfer_offline(target)
    print(json.dumps(receipt, sort_keys=True))


def transfer_offline(target: dict) -> dict:
    """Public local-only administration: both control processes must be stopped."""
    from robotactile.control_state import _lock, _private
    from robotactile.coordinator import Coordinator

    root = Path(_descriptor(target)["source_state"])
    _private(root)
    with _lock(root / "batch-service.lock"):
        coordinator = Coordinator(root, read_queue_document(root / "plan.json"))
        try:
            return reserve_transfer(coordinator, target)
        finally:
            coordinator.close()


if __name__ == "__main__":
    main()
