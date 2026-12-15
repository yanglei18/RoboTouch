"""Read the pinned legacy metadata snapshot without SSH, workers or ledger writes.

This migration-edge adapter deliberately does not translate legacy conditions,
models or protocol hashes into a new FrozenProtocol. A different protocol needs
its own acceptance evidence, not a seed-only match against this index.
"""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path

from robotactile.continuation import AcceptedIndex
from robotactile.protocol import GroupKey, content_hash, require_sha256


def _read_pinned(path: Path, expected: str) -> dict:
    require_sha256(expected)
    raw = path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != expected:
        raise ValueError(f"historical input hash mismatch: {path}")
    return json.loads(raw)


def historical_pending(
    canonical: Path, canonical_sha256: str, readback: Path, readback_sha256: str
) -> dict:
    frozen = _read_pinned(canonical, canonical_sha256)
    observed = _read_pinned(readback, readback_sha256)
    if (
        frozen.get("schema") != "robotactile_canonical_experiment_v1"
        or frozen.get("status") != "frozen"
        or observed.get("schema") != "robotactile.historical-exclusion-readback.v1"
        or observed.get("source_campaign") != frozen["source_campaign"]
        or observed.get("protocol_sha256") != frozen["protocol"]["protocol_sha256"]
        or observed.get("expected_seeds") != frozen["seeds"]
        or observed.get("conflicts") != []
    ):
        raise ValueError(
            "historical readback conflicts with its original frozen configuration"
        )
    protocol_sha = frozen["protocol"]["protocol_sha256"]
    cohort = tuple(
        GroupKey(protocol_sha, frozen["model"], frozen["task"], seed)
        for seed in frozen["seeds"]
    )
    if len(set(cohort)) != len(cohort):
        raise ValueError("duplicate frozen seed")
    groups = []
    for row in observed["historical_accepted_records"]:
        if row.get("errors") != []:
            raise ValueError("historical group has unresolved validation errors")
        for field in ("group_sha256", "paired_receipt_file_sha256"):
            require_sha256(row[field])
        groups.append(
            {
                "model": frozen["model"],
                "task": frozen["task"],
                "seed": row["seed"],
                "artifact_uri": row["path"],
                "artifact_sha256": row["sha256"],
                "group_sha256": row["group_sha256"],
                "paired_receipt_file_sha256": row["paired_receipt_file_sha256"],
            }
        )
    document = {
        "schema": "robotactile.accepted-index.v1",
        "protocol_sha256": protocol_sha,
        "source": {
            "campaign": frozen["source_campaign"],
            "canonical_file_sha256": canonical_sha256,
            "readback_file_sha256": readback_sha256,
            "original_protocol_identity": frozen["protocol"],
            "conditions": frozen["conditions"],
            "scope": observed["scope"],
        },
        "groups": groups,
    }
    index = AcceptedIndex.from_dict(document, expected_sha256=content_hash(document))
    pending = index.pending(cohort)
    if sorted(observed["missing_seeds"]) != sorted(key.seed for key in pending):
        raise ValueError(
            "historical missing count disagrees with unique accepted identities"
        )
    return {**index.report(cohort), "accepted_index": index.descriptor}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--canonical", type=Path, required=True)
    parser.add_argument("--canonical-sha256", required=True)
    parser.add_argument("--readback", type=Path, required=True)
    parser.add_argument("--readback-sha256", required=True)
    args = parser.parse_args()
    print(json.dumps(historical_pending(**vars(args)), indent=2))


if __name__ == "__main__":
    main()
