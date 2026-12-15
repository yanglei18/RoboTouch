"""Unprivileged attempt execution. No ledger, scheduler or cleanup authority."""

from __future__ import annotations

import argparse
import hashlib
import importlib
import os
import signal
import time
from dataclasses import asdict
from pathlib import Path
from typing import Callable

from robotactile.artifacts import read_json, write_json
from robotactile.protocol import FrozenProtocol, require_sha256
from robotactile.results import ExecutionBinding, Failure, FailureKind
from robotactile.runner import RuntimeFailure, execute_group


def load_component(reference: str, source_sha256: str) -> Callable:
    """Explicit administrator-selected Python component, never plugin auto-discovery.

    The environment/package is trusted code. A source digest detects accidental
    drift; importing Python is not a sandbox or a dependency attestation.
    """
    require_sha256(source_sha256)
    module_name, separator, name = reference.partition(":")
    if not separator or not module_name or not name.isidentifier():
        raise ValueError("component must be an explicit module:attribute")
    module = importlib.import_module(module_name)
    source = getattr(module, "__file__", None)
    if (
        not source
        or hashlib.sha256(Path(source).read_bytes()).hexdigest() != source_sha256
    ):
        raise ValueError("component source identity changed")
    component = getattr(module, name)
    if not callable(component):
        raise ValueError("component is not callable")
    return component


def run_request(request: Path) -> int:
    doc = read_json(request)
    if doc.get("schema") != "robotactile.worker-request.v1":
        raise ValueError("unknown worker request")
    protocol = FrozenProtocol.from_dict(doc["protocol"])
    binding = ExecutionBinding.from_dict(doc["binding"])
    if binding.key not in protocol.group_keys():
        raise ValueError("request is outside the frozen cohort")
    require_sha256(doc["owner_sha256"])
    if os.environ.get("ROBOTACTILE_EXECUTION_OWNER") != doc["owner_sha256"]:
        raise ValueError("worker invocation does not match the prepared owner")
    workspace = Path(doc["workspace"])
    if not workspace.is_absolute() or workspace.is_symlink() or not workspace.is_dir():
        raise ValueError("worker requires an existing non-symlink attempt workspace")
    if binding.output_uri != str(workspace / "output"):
        raise ValueError("runtime output must remain inside the attempt workspace")
    progress_path = Path(doc.get("progress_path", str(workspace / "progress.json")))
    if not progress_path.is_absolute() or progress_path.is_symlink():
        raise ValueError("worker progress requires an absolute non-symlink path")
    # The supervisor launches once; this exclusive marker is a second local
    # guard against accidentally invoking the same request twice.
    write_json(
        workspace / "started.json",
        {
            "binding_sha256": binding.sha256,
            "owner_sha256": doc["owner_sha256"],
            **({"progress_path": str(progress_path)} if "progress_path" in doc else {}),
        },
    )
    sequence = 0
    resource_close_sequence = None

    def progress(condition: str, stage: str) -> None:
        nonlocal sequence, resource_close_sequence
        sequence += 1
        if stage == "resource_close_started":
            resource_close_sequence = sequence
        elif stage == "resource_close_finished":
            resource_close_sequence = None
        write_json(
            progress_path,
            {
                "schema": "robotactile.worker-progress.v1",
                "binding_sha256": binding.sha256,
                "sequence": sequence,
                "condition": condition,
                "stage": stage,
                "observed_monotonic": time.monotonic(),
                "resource_close_sequence": resource_close_sequence,
            },
            replace=True,
        )

    def checkpoint(results, failure, phase):
        write_json(
            workspace / "candidate.json",
            {
                "schema": "robotactile.worker-candidate.v1",
                "binding_sha256": binding.sha256,
                "protocol_sha256": protocol.sha256,
                "phase": phase,
                "results": [asdict(r) for r in results],
                "failure": asdict(failure) if failure else None,
            },
            replace=True,
        )

    def factory(selected_protocol, selected_binding):
        # Import/construction errors also become durable candidate failures.
        constructor = load_component(doc["factory"], doc["factory_sha256"])
        return constructor(selected_protocol, selected_binding)

    def terminate(_signum, _frame):
        raise RuntimeFailure(
            Failure("controller_termination", FailureKind.DETERMINISTIC)
        )

    old = signal.signal(signal.SIGTERM, terminate)
    try:
        execution = execute_group(
            protocol, binding, factory, progress=progress, checkpoint=checkpoint
        )
        return 0 if execution.failure is None else 1
    finally:
        signal.signal(signal.SIGTERM, old)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--request", type=Path, required=True)
    args = parser.parse_args()
    return run_request(args.request)


if __name__ == "__main__":
    raise SystemExit(main())
