"""Export one fixed accepted seed per task without running models or changing ledgers.

This CPU-only deployment example uses an explicit SSH/node config. PNG and JSON
previews are derived files; the accepted condition files remain read-only.
"""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import shlex
import sqlite3
import subprocess
import tarfile
import tempfile
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

from robotactile.noise_contract import fault_timing_summary
from robotactile.protocol import FrozenProtocol


def plan_contexts(plan: dict) -> dict[str, dict]:
    return {
        FrozenProtocol.from_dict(row["protocol"]).sha256: row["protocol"]
        for row in plan["contexts"]
    }


def attach_timings(index: dict, contexts: dict[str, dict]) -> None:
    """Enrich derived rows using exact protocol identities, never profile guesses."""
    for row in index["samples"]:
        protocol = contexts[row["protocol_sha256"]]
        if row["task"] not in protocol["tasks"] or row["seed"] not in protocol["seeds"]:
            raise ValueError("preview row is outside its frozen protocol")
        row["fault_timing"] = fault_timing_summary(
            protocol["semantics"]["manifests"][row["condition"]]
        )


def selected_attempts(plan: dict, ledger: Path) -> list[dict]:
    """Choose by ascending seed, never task score or visible fault magnitude."""
    allowed = {row["attempt_id"] for row in plan["groups"]}
    with sqlite3.connect(f"{ledger.resolve().as_uri()}?mode=ro", uri=True) as db:
        rows = db.execute(
            "SELECT a.binding,a.binding_hash,a.results FROM attempts a "
            "JOIN accepted x ON a.id=x.attempt_id WHERE a.state='accepted'"
        ).fetchall()
    candidates = []
    for binding, digest, results in rows:
        item = json.loads(binding)
        if item["attempt_id"] in allowed:
            candidates.append(
                {
                    "binding": item,
                    "binding_sha256": digest,
                    "results": json.loads(results),
                }
            )
    chosen = {}
    for row in sorted(
        candidates,
        key=lambda r: (r["binding"]["key"]["task"], r["binding"]["key"]["seed"]),
    ):
        chosen.setdefault(row["binding"]["key"]["task"], row)
    return list(chosen.values())


def command(argv: list[str], **kwargs) -> subprocess.CompletedProcess:
    return subprocess.run(argv, check=True, capture_output=True, timeout=1800, **kwargs)


def ssh(node: dict, argv: list[str]) -> subprocess.CompletedProcess:
    return command([*node["ssh"], shlex.join(argv)])


def scp(node: dict, source: str, destination: str, *, recursive: bool = False) -> None:
    command([*node["scp"], *(["-r"] if recursive else []), source, destination])


def download_preview(node: dict, source: str, destination: Path) -> None:
    """One transfer per preview, avoiding a network round trip per small PNG."""
    payload = ssh(node, ["tar", "-C", source, "-cf", "-", "."]).stdout
    with tarfile.open(fileobj=io.BytesIO(payload), mode="r:") as archive:
        members = archive.getmembers()
        if len(members) > 100 or sum(item.size for item in members) > 64 * 1024 * 1024:
            raise ValueError("preview archive exceeds size limit")
        for member in members:
            path = Path(member.name)
            if (
                path.is_absolute()
                or ".." in path.parts
                or not (member.isdir() or member.isfile())
            ):
                raise ValueError("unsafe preview archive member")
            target = destination / path
            if member.isdir():
                target.mkdir(parents=True, exist_ok=True)
            else:
                target.parent.mkdir(parents=True, exist_ok=True)
                with archive.extractfile(member) as stream:
                    target.write_bytes(stream.read())


def export(config: dict, *, metadata_only: bool = False) -> dict:
    plan = json.loads(Path(config["plan"]).read_text())
    if plan["lineage"] != config["campaign_id"]:
        raise ValueError("preview config/plan campaign mismatch")
    if len({row["key"]["model"] for row in plan["groups"]}) > 1:
        raise ValueError("one preview workspace must bind a single model")
    selected = selected_attempts(plan, Path(config["ledger"]))
    contexts = plan_contexts(plan)
    module = (
        Path(__file__).resolve().parents[2] / "src/robotactile/observation_preview.py"
    )
    module_hash = hashlib.sha256(module.read_bytes()).hexdigest()
    destination = Path(config["output"])
    destination.mkdir(parents=True, exist_ok=True)
    index_path = destination / "index.json"
    index = {
        "schema": "robotactile.input-preview-index.v1",
        "campaign_id": config["campaign_id"],
        "workspace_id": config["workspace_id"],
        "sampling_strategy": "lowest_accepted_seed_per_task",
        "tool_sha256": module_hash,
        "expected_samples": sum(len(item["results"]) for item in selected),
        "samples": [],
        "errors": [],
    }
    if index_path.exists():
        old = json.loads(index_path.read_text())
        if (old["campaign_id"], old["workspace_id"]) != (
            index["campaign_id"],
            index["workspace_id"],
        ):
            raise ValueError("refuse cross-campaign preview directory")
        if metadata_only and old.get("tool_sha256") != module_hash:
            raise ValueError("metadata refresh requires matching preview extractor")
        if old.get("tool_sha256") == module_hash:
            identities = {
                (item["binding"]["attempt_id"], item["binding_sha256"])
                for item in selected
            }
            index["samples"] = [
                row
                for row in old["samples"]
                if (row["attempt_id"], row["binding_sha256"]) in identities
                and (destination / row["sample_path"]).is_file()
            ]
    elif metadata_only:
        raise ValueError("no existing preview index to enrich")
    attach_timings(index, contexts)
    if metadata_only:
        index["errors"] = old.get("errors", [])
    lock = threading.Lock()

    def publish() -> None:
        index["generated_at"] = datetime.now(timezone.utc).isoformat()
        index["samples"].sort(key=lambda r: (r["task"], r["condition"]))
        temporary = index_path.with_suffix(".tmp")
        temporary.write_text(json.dumps(index, ensure_ascii=False, indent=2) + "\n")
        temporary.replace(index_path)

    publish()
    if metadata_only:
        return index  # no SSH, payload extraction or result/ledger changes
    assignments: dict[str, list] = {}
    for item in selected:
        assignments.setdefault(item["binding"]["host"], []).append(item)

    def node_work(name: str, items: list[dict]) -> None:
        node = config["nodes"][name]
        root = f"{node['tool_root']}/{module_hash}"
        remote_module = f"{root}/observation_preview.py"
        try:
            ssh(node, ["mkdir", "-p", root])
            scp(node, str(module), f"{node['address']}:{remote_module}")
            # Install parser into this private tool directory, not the model env.
            ssh(
                node,
                [
                    node["python"],
                    "-m",
                    "pip",
                    "install",
                    "--disable-pip-version-check",
                    "--quiet",
                    "--no-deps",
                    "--target",
                    f"{root}/deps",
                    "ijson>=3.3,<4",
                ],
            )
        except (subprocess.SubprocessError, OSError) as error:
            with lock:
                index["errors"].append({"node": name, "error": str(error)})
                publish()
            return
        for item in items:
            binding = item["binding"]
            key = binding["key"]
            context = contexts[key["protocol_sha256"]]
            case = next(
                c
                for c in context["semantics"]["component_cases"]
                if c["task"] == key["task"] and c["seed"] == key["seed"]
            )
            # Read the exact frozen request; do not guess the zero-fill shape.
            request_path = case["options"]["request"]
            request_raw = ssh(node, ["cat", request_path]).stdout
            if (
                hashlib.sha256(request_raw).hexdigest()
                != case["options"]["request_sha256"]
            ):
                raise ValueError("frozen request hash mismatch")
            request = json.loads(request_raw)
            for result in sorted(item["results"], key=lambda r: r["condition"]):
                condition = result["condition"]
                if not condition.replace("-", "").replace("_", "").isalnum():
                    raise ValueError("invalid condition path")
                identity = hashlib.sha256(
                    (item["binding_sha256"] + condition + module_hash).encode()
                ).hexdigest()
                local = destination / "samples" / identity
                relative = f"samples/{identity}/sample.json"
                row = {
                    **key,
                    "condition": condition,
                    "attempt_id": binding["attempt_id"],
                    "binding_sha256": item["binding_sha256"],
                    "sample_path": relative,
                    "fault_timing": fault_timing_summary(
                        context["semantics"]["manifests"][condition]
                    ),
                }
                if (
                    any(r["sample_path"] == relative for r in index["samples"])
                    and (local / "sample.json").is_file()
                ):
                    continue
                remote_output = f"{root}/samples/{identity}"
                expected = {
                    "binding_sha256": item["binding_sha256"],
                    "condition": condition,
                    "context.task": key["task"],
                    "context.initial_seed": key["seed"],
                }
                args = [
                    "nice",
                    "-n",
                    "19",
                    "env",
                    f"PYTHONPATH={root}/deps:{node['pythonpath']}",
                    node["python"],
                    remote_module,
                    f"{binding['output_uri']}/{condition}.json",
                    remote_output,
                    "--expected-binding",
                    json.dumps(expected),
                ]
                if case["factory"] == "legacy_n0:create":
                    args.append("--n0-live-profile")
                    if request["tactile_availability_mode"] == "zero_fill_v1":
                        args += [
                            "--n0-zero-shape",
                            *map(str, request["tactile_zero_shape"]),
                        ]
                try:
                    # An interrupted transfer can reuse a completed immutable preview.
                    probe = subprocess.run(
                        [
                            *node["ssh"],
                            shlex.join(["test", "-f", f"{remote_output}/sample.json"]),
                        ],
                        capture_output=True,
                        timeout=100,
                    )
                    if probe.returncode != 0:
                        ssh(node, args)
                    local.parent.mkdir(parents=True, exist_ok=True)
                    with tempfile.TemporaryDirectory(
                        prefix="preview-transfer-", dir=local.parent
                    ) as temporary:
                        downloaded = Path(temporary) / identity
                        downloaded.mkdir()
                        download_preview(node, remote_output, downloaded)
                        data = json.loads((downloaded / "sample.json").read_text())
                        if (
                            data["source"]["binding"]["binding_sha256"]
                            != item["binding_sha256"]
                            or data["source"]["binding"]["condition"] != condition
                        ):
                            raise ValueError("downloaded preview binding mismatch")
                        if not local.exists():
                            downloaded.rename(local)
                    with lock:
                        if not any(
                            r["sample_path"] == relative for r in index["samples"]
                        ):
                            index["samples"].append(row)
                        publish()
                    print(
                        json.dumps(
                            {"exported": condition, "task": key["task"], "node": name}
                        ),
                        flush=True,
                    )
                except (subprocess.SubprocessError, OSError, ValueError) as error:
                    details = getattr(error, "stderr", b"") or b""
                    with lock:
                        index["errors"].append(
                            {
                                "task": key["task"],
                                "condition": condition,
                                "error": str(error),
                                "detail": details.decode(errors="replace")[-1200:],
                            }
                        )
                        publish()
                    print(
                        json.dumps(
                            {
                                "failed": condition,
                                "task": key["task"],
                                "error": str(error),
                            }
                        ),
                        flush=True,
                    )

    with ThreadPoolExecutor(max_workers=len(assignments) or 1) as pool:
        futures = {
            name: pool.submit(node_work, name, items)
            for name, items in assignments.items()
        }
        for name, future in futures.items():
            try:
                future.result()
            except (
                subprocess.SubprocessError,
                OSError,
                ValueError,
                KeyError,
                StopIteration,
            ) as error:
                with lock:
                    index["errors"].append({"node": name, "error": str(error)})
                    publish()
    return index


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("config", type=Path)
    parser.add_argument(
        "--metadata-only",
        action="store_true",
        help="refresh timing from frozen plan; no SSH or image export",
    )
    arguments = parser.parse_args()
    summary = export(
        json.loads(arguments.config.read_text()), metadata_only=arguments.metadata_only
    )
    print(
        json.dumps(
            {"samples": len(summary["samples"]), "errors": len(summary["errors"])}
        )
    )
