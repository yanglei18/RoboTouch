"""One small public command surface; GPU launches require a qualified plugin."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from robotouch.sdk.commands import add_arguments


def main() -> int:
    parser = argparse.ArgumentParser(
        prog="robotouch",
        description="Evaluate a policy under tactile faults or inspect saved results.",
        epilog=(
            "Start on CPU with 'robotouch evaluate --demo --output robotouch-output/contact'. "
            "Use 'robotouch report --input robotouch-output/contact' to reopen the summary."
        ),
    )
    commands = parser.add_subparsers(dest="command", required=True)
    demo = commands.add_parser(
        "demo", help="CPU synthetic all-fault pipeline, not formal results"
    )
    demo.add_argument("--output", type=Path, required=True)
    demo.add_argument("--policy", choices=("step", "chunk", "both"), default="step")
    report = commands.add_parser(
        "report", help="read local SDK reports or verify synthetic receipts offline"
    )
    source = report.add_mutually_exclusive_group(required=True)
    source.add_argument("--run", type=Path, help="Existing synthetic receipt directory")
    source.add_argument("--input", type=Path, help="Local SDK results directory")
    add_arguments(commands)
    score = commands.add_parser(
        "score",
        help="revalidate explicit publications and compute paired outcome statistics; no GPU or ledger",
    )
    score.add_argument("--protocol", type=Path, required=True)
    score.add_argument("--publication", type=Path, required=True, action="append")
    score.add_argument(
        "--validator",
        required=True,
        help="trusted module:callable, never selected from a result package",
    )
    score.add_argument("--validator-sha256", required=True)
    replay = commands.add_parser(
        "replay-outcome",
        help="offline lift-bottle rule replay from a publication and its trusted original plan; no launches",
    )
    replay.add_argument(
        "--plan",
        type=Path,
        required=True,
        help="trusted supervised plan; imports its explicitly declared validator",
    )
    replay.add_argument("--publication", type=Path, required=True)
    replay.add_argument("--condition", default="Clean")
    model_config = commands.add_parser(
        "model-config", help="describe native config fields without starting a client"
    )
    model_config.add_argument("--model", required=True)
    inspect = commands.add_parser(
        "inspect", help="read an explicit protocol, never active global config"
    )
    inspect.add_argument("--protocol", type=Path, required=True)
    status = commands.add_parser(
        "status", help="read ledger progress with source freshness"
    )
    status.add_argument("--protocol", type=Path, required=True)
    status.add_argument("--ledger", type=Path, required=True)
    for name, help_text in (
        (
            "batch-plan",
            "prepare a frozen cohort across explicit GPU/node profiles; no launch",
        ),
        (
            "batch-recover",
            "prepare selected failed whole groups from verified cleanup snapshots; no launch",
        ),
    ):
        command = commands.add_parser(name, help=help_text)
        command.add_argument("--config", type=Path, required=True)
        command.add_argument("--output", type=Path, required=True)
        command.add_argument(
            "--source", type=Path, action="append", required=name == "batch-recover"
        )
    snapshot = commands.add_parser(
        "batch-snapshot",
        help="read an original plan and matching ledger into a portable snapshot",
    )
    snapshot.add_argument("--plan", type=Path, required=True)
    snapshot.add_argument("--ledger", type=Path, required=True)
    snapshot.add_argument("--output", type=Path)
    summary = commands.add_parser(
        "batch-summary",
        help="accepted-only recorded metrics from explicit node snapshots; no scientific revalidation",
    )
    summary.add_argument("--source", type=Path, action="append", required=True)
    summary.add_argument("--output", type=Path)
    deploy = commands.add_parser(
        "deploy",
        help="transfer declared pinned files; no environment installation or launches",
    )
    deploy.add_argument("--config", type=Path, required=True)
    deploy.add_argument("--output", type=Path)
    supervise = commands.add_parser(
        "supervise",
        help="explicit Linux node/fleet execution with tier-bound acceptance",
    )
    supervise.add_argument("--config", type=Path, required=True)
    supervise.add_argument(
        "--status",
        type=Path,
        help="fleet snapshot updated after every node observation",
    )
    supervise.add_argument(
        "--fleet",
        action="store_true",
        help="dispatch fixed SSH node plans through their existing controllers",
    )
    supervise.add_argument(
        "--runtime", type=Path, help="optional worker/probe environment JSON"
    )
    supervise.add_argument(
        "--control-dir",
        type=Path,
        help="persistent node-local state; safely migrate an existing stopped controller without changing its plan",
    )
    supervise_mode = supervise.add_mutually_exclusive_group()
    supervise_mode.add_argument(
        "--once", action="store_true", help="advance each lane once, not a whole batch"
    )
    supervise_mode.add_argument(
        "--watch",
        action="store_true",
        help="keep the controller alive after plan completion",
    )
    supervise.add_argument(
        "--recover-boot",
        action="store_true",
        help="explicitly retire prior-boot owners on the same enrolled machine; never relaunch them",
    )
    qualify = commands.add_parser(
        "qualify-clean",
        help="retired entry; use supervise with an explicit Clean engineering plan",
    )
    qualify.add_argument("--config", type=Path, required=True)
    qualify.add_argument(
        "--output",
        type=Path,
        required=True,
        help="new output directory; never overwritten",
    )
    qualify.add_argument(
        "--runtime", type=Path, help="optional worker/probe environment JSON"
    )
    qualification_report = commands.add_parser(
        "qualification-report", help="offline Clean smoke evidence; no GPU launches"
    )
    qualification_report.add_argument(
        "--run", type=Path, required=True, action="append"
    )
    commands.add_parser(
        "capabilities", help="report implemented vs unqualified capabilities"
    )
    queue_plan = commands.add_parser(
        "queue-plan",
        help="prepare a shared mixed-protocol queue from explicit templates; no launch",
    )
    queue_plan.add_argument("--plan", type=Path, action="append", required=True)
    queue_plan.add_argument("--lineage", required=True)
    queue_plan.add_argument("--output", type=Path, required=True)
    queue_plan.add_argument("--source", type=Path, action="append", default=[])
    queue_plan.add_argument(
        "--fresh",
        action="store_true",
        help="explicitly declare templates never launched",
    )
    queue_plan.add_argument(
        "--repaired-attempts",
        type=Path,
        help="approved original failed attempt IDs mapped to repair reasons",
    )
    queue_serve = commands.add_parser(
        "queue-serve",
        help="run the single loopback coordinator; remote nodes connect over SSH tunnels",
    )
    queue_serve.add_argument("--plan", type=Path, required=True)
    queue_serve.add_argument("--state", type=Path, required=True)
    queue_serve.add_argument("--tokens", type=Path, required=True)
    queue_serve.add_argument("--port", type=int, default=0)
    queue_serve.add_argument(
        "--fleet",
        type=Path,
        help="active deployment subset; retain the full frozen queue and history",
    )
    queue_serve.add_argument(
        "--recovery-config",
        type=Path,
        help="bounded automatic recovery and execution profiles; scientific plan unchanged",
    )
    queue_serve.add_argument(
        "--historical-source",
        type=Path,
        action="append",
        default=[],
        help="read-only batch-source evidence for full cohort display; never expands the queue",
    )
    batch_serve = commands.add_parser(
        "batch-serve", help="keep the original queue coordinator and fleet alive"
    )
    batch_serve.add_argument("--plan", type=Path, required=True)
    batch_serve.add_argument("--fleet", type=Path, required=True)
    batch_serve.add_argument("--state", type=Path, required=True)
    batch_serve.add_argument("--tokens", type=Path, required=True)
    batch_serve.add_argument("--port", type=int, required=True)
    batch_serve.add_argument("--fleet-status", type=Path)
    batch_serve.add_argument("--recovery-config", type=Path)
    batch_serve.add_argument(
        "--historical-source", type=Path, action="append", default=[]
    )
    batch_serve.add_argument("--max-restarts", type=int, default=8)
    monitor = commands.add_parser("monitor", help="read-only live campaign dashboard")
    monitor.add_argument("--status", type=Path, required=True)
    monitor.add_argument("--port", type=int, default=8765)
    dashboard_parser = commands.add_parser(
        "dashboard", help="serve packaged UI from local coordinator, ledger and GPU evidence"
    )
    gpu_parser = commands.add_parser(
        "gpu-collect", help="read GPU telemetry over independent per-node SSH channels"
    )
    selected_command = sys.argv[1] if len(sys.argv) > 1 else None
    if selected_command == "dashboard":
        from robotouch.dashboard.server import add_arguments as dashboard_arguments

        dashboard_arguments(dashboard_parser)
    elif selected_command == "gpu-collect":
        from robotouch.operations.gpu_collect import add_arguments as gpu_arguments

        gpu_arguments(gpu_parser)
    noise = commands.add_parser(
        "noise-manifests", help="compile a shared noise contract; no GPU or launch"
    )
    noise.add_argument("--contract", type=Path, required=True)
    noise.add_argument(
        "--inputs",
        type=Path,
        required=True,
        help="JSON: horizon, cadence, operator seed, slots and frozen reference assets; random onset also requires onset_task/onset_seed",
    )
    noise.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if hasattr(args, "local_action") or (args.command == "report" and args.input is not None):
        from robotouch.sdk.commands import run

        try:
            return run(args)
        except (OSError, ValueError, KeyError, TypeError, ImportError, RuntimeError) as exc:
            parser.error(str(exc))
    if args.command == "dashboard":
        from robotouch.dashboard.server import run

        run(args)
        return 0
    if args.command == "gpu-collect":
        from robotouch.operations.gpu_collect import run

        return run(args)
    if args.command == "noise-manifests":
        from robotouch.artifacts import read_json, write_json
        from robotouch.kernel.contracts import canonical_hash
        from robotouch.kernel.fault_timing import (
            ZERO_ONE_ONSET_DERIVATION,
            resolve_start_index,
        )
        from robotouch.noise_contract import materialize_noise_contract

        try:
            contract, inputs = read_json(args.contract), read_json(args.inputs)
            inputs["sensor_slots"] = tuple(inputs["sensor_slots"])
            manifests = materialize_noise_contract(contract, **inputs)
            data = {
                "schema": "robotactile.noise-manifests.v1",
                "contract_sha256": canonical_hash(contract),
                "formal_profile": contract["formal_profile"],
                "manifests": {
                    label: manifest.to_dict() if manifest else None
                    for label, manifest in manifests.items()
                },
            }
            choices = contract["fault_timing"]["start_index"]
            if isinstance(choices, (list, tuple)):
                data["fault_onset_sampling"] = {
                    "mode": "uniform_zero_one_v1",
                    "derivation": ZERO_ONE_ONSET_DERIVATION,
                    "task": inputs["onset_task"],
                    "seed": inputs["onset_seed"],
                    "candidates": list(choices),
                    "start_index": resolve_start_index(
                        choices,
                        task=inputs["onset_task"],
                        seed=inputs["onset_seed"],
                        stop=inputs["observation_horizon"],
                    ),
                }
            args.output.parent.mkdir(parents=True, exist_ok=True)
            write_json(args.output, data)
        except (OSError, ValueError, KeyError, TypeError) as exc:
            parser.error(str(exc))
        print(
            json.dumps(
                {
                    "output": str(args.output),
                    "contract_sha256": data["contract_sha256"],
                    "conditions": len(manifests),
                }
            )
        )
        return 0
    if args.command == "deploy":
        from robotouch.artifacts import write_json
        from robotouch.deployment import deploy_fleet

        try:
            if args.output is not None and (
                args.output.exists() or args.output.is_symlink()
            ):
                raise ValueError("deployment receipt exists; choose a new output path")
            data = deploy_fleet(args.config)
            if args.output is not None:
                args.output.parent.mkdir(parents=True, exist_ok=True)
                write_json(args.output, data)
        except (OSError, ValueError, KeyError, TypeError, RuntimeError) as exc:
            parser.error(str(exc))
        print(json.dumps(data, indent=2, ensure_ascii=False))
        return 0 if data["successful"] else 1
    if args.command == "queue-plan":
        from robotouch.artifacts import read_json, write_json
        from robotouch.planning import build_shared_queue

        try:
            document = build_shared_queue(
                [read_json(p) for p in args.plan],
                lineage=args.lineage,
                sources=[read_json(p) for p in args.source],
                fresh=args.fresh,
                repaired_attempts=read_json(args.repaired_attempts)
                if args.repaired_attempts
                else None,
            )
            args.output.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            write_json(args.output, document)
        except (OSError, ValueError, KeyError, TypeError) as exc:
            parser.error(str(exc))
        print(
            json.dumps(
                {
                    "queue_plan": str(args.output),
                    "planned_groups": len(document["groups"]),
                    "launches_performed": 0,
                }
            )
        )
        return 0
    if args.command == "batch-serve":
        from robotouch.batch_service import run_batch_service

        try:
            data = run_batch_service(
                plan=args.plan,
                fleet=args.fleet,
                state=args.state,
                tokens=args.tokens,
                port=args.port,
                fleet_status=args.fleet_status,
                recovery_config=args.recovery_config,
                historical_sources=tuple(args.historical_source),
                max_restarts=args.max_restarts,
            )
        except (OSError, ValueError, KeyError, TypeError, RuntimeError) as exc:
            parser.error(str(exc))
        print(json.dumps(data, indent=2, ensure_ascii=False))
        return (
            0
            if data["outcome"] == "accepted"
            else 130
            if data["outcome"] == "interrupted"
            else 1
        )
    if args.command == "queue-serve":
        from robotouch.artifacts import read_json
        from robotouch.coordinator import serve_coordinator
        from robotouch.retry import QueueRecoveryPolicy

        recovery = read_json(args.recovery_config) if args.recovery_config else {}
        if not isinstance(recovery, dict) or recovery.keys() - {
            "policy",
            "authorizations",
            "profiles",
        }:
            raise ValueError(
                "recovery config accepts policy, authorizations and profiles"
            )
        policy = recovery.get("policy")
        if policy is not None:
            policy = dict(policy)
            if "retryable_codes" in policy:
                policy["retryable_codes"] = frozenset(policy["retryable_codes"])
            policy = QueueRecoveryPolicy(**policy)

        serve_coordinator(
            args.plan,
            args.state,
            args.tokens,
            port=args.port,
            historical_sources=args.historical_source,
            recovery_policy=policy,
            recovery_authorizations=recovery.get("authorizations"),
            execution_profiles=recovery.get("profiles"),
            fleet_path=args.fleet,
        )
        return 0
    if args.command == "monitor":
        from contextlib import suppress

        from robotouch.monitor import monitor_server

        with (
            monitor_server(args.status, port=args.port) as server,
            suppress(KeyboardInterrupt),
        ):
            server.serve_forever()
        return 0
    if args.command.startswith("batch-"):
        import sqlite3

        try:
            data = _batch_command(args)
        except (OSError, ValueError, KeyError, TypeError, sqlite3.Error) as exc:
            parser.error(str(exc))
        print(json.dumps(data, indent=2, ensure_ascii=False))
        return 0
    if args.command == "supervise":
        if args.fleet:
            from robotouch.fleet import run_fleet_config

            if (
                args.runtime is not None
                or args.watch
                or args.recover_boot
                or args.control_dir is not None
            ):
                parser.error(
                    "fleet runtime profiles and control_dir belong to node entries; "
                    "watch/recover-boot remain node-local"
                )
            try:
                data = run_fleet_config(
                    args.config, once=args.once, status_path=args.status
                )
            except (OSError, ValueError, KeyError, TypeError, RuntimeError) as exc:
                parser.error(str(exc))
            print(json.dumps(data, indent=2, ensure_ascii=False))
            if args.once:
                return (
                    0
                    if all(
                        row["status"] == "observed"
                        and not row["batch"]["controller_error"]
                        for row in data["nodes"].values()
                    )
                    else 1
                )
            return 0 if data["batch"]["successful"] else 1
        if args.status is not None:
            parser.error(
                "--status is fleet-only; node status remains in controller_state"
            )
        from robotouch.controller import run_config

        try:
            options = {} if args.runtime is None else {"runtime_path": args.runtime}
            if args.control_dir is not None:
                options["control_dir"] = args.control_dir
            data = run_config(
                args.config,
                once=args.once,
                watch=args.watch,
                recover_boot=args.recover_boot,
                **options,
            )
        except (OSError, ValueError, KeyError, TypeError, RuntimeError) as exc:
            parser.error(str(exc))
        print(json.dumps(data, indent=2, ensure_ascii=False))
        controller_failed = any(
            lane.get("state") == "controller_error"
            for lane in data.get("lanes", {}).values()
        )
        if args.once:
            # A single tick makes no batch-completion claim, but still reports
            # control-plane failure instead of a misleading successful exit.
            return 1 if controller_failed else 0
        successful = (
            data.get("batch", {}).get("successful") is True
            and not data.get("inflight_gpu_uuids")
            and not controller_failed
        )
        return 0 if successful else 1
    elif args.command == "qualify-clean":
        from robotouch.qualification import MIGRATION_MESSAGE

        parser.error(MIGRATION_MESSAGE)
    elif args.command == "qualification-report":
        from robotouch.qualification_report import read_qualifications

        try:
            data = read_qualifications(args.run)
        except (OSError, ValueError, KeyError, TypeError) as exc:
            parser.error(str(exc))
        print(json.dumps(data, indent=2, ensure_ascii=False))
        return 0 if all(row["status"] == "passed" for row in data["runs"]) else 1
    elif args.command == "replay-outcome":
        from functools import partial

        from robotouch import qualification_runtime
        from robotouch.artifacts import read_json
        from robotouch.protocol import FrozenProtocol
        from robotouch.results import ExecutionBinding
        from robotouch.task_outcomes import read_lift_bottle_outcome
        from robotouch.worker import load_component

        try:
            plan = read_json(args.plan)
            if plan.get("schema") != "robotactile.supervised-plan.v1":
                raise ValueError("expected an explicit original supervised plan")
            manifest = read_json(args.publication / "manifest.json")
            matches = [
                job["binding"]
                for job in plan["jobs"]
                if job["binding"] == manifest["binding"]
            ]
            if len(matches) != 1:
                raise ValueError("publication must match exactly one original plan job")
            validator = load_component(plan["validator"], plan["validator_sha256"])
            if plan["validator"] in {
                qualification_runtime.CLEAN_VALIDATOR,
                qualification_runtime.ENGINEERING_VALIDATOR,
                qualification_runtime.LIVE_VALIDATOR,
            }:
                validator = partial(validator, max_condition_bytes=plan["max_bytes"])
            data = read_lift_bottle_outcome(
                FrozenProtocol.from_dict(plan["protocol"]),
                ExecutionBinding.from_dict(matches[0]),
                args.publication,
                validator=validator,
                validator_sha256=plan["validator_sha256"],
                condition=args.condition,
                max_files=plan["max_files"],
                max_bytes=plan["max_bytes"],
            )
        except (
            OSError,
            ValueError,
            KeyError,
            TypeError,
            ImportError,
            AttributeError,
            RuntimeError,
        ) as exc:
            parser.error(str(exc))
        print(json.dumps(data, indent=2, ensure_ascii=False))
        return {"matched": 0, "mismatch": 1, "unverifiable": 2}[data["status"]]
    elif args.command == "score":
        from robotouch.protocol import FrozenProtocol
        from robotouch.scoring import read_scores
        from robotouch.worker import load_component

        try:
            data = read_scores(
                FrozenProtocol.load(args.protocol),
                args.publication,
                validator=load_component(args.validator, args.validator_sha256),
                validator_sha256=args.validator_sha256,
            )
        except (
            OSError,
            ValueError,
            KeyError,
            TypeError,
            ImportError,
            AttributeError,
            RuntimeError,
        ) as exc:
            parser.error(str(exc))
        print(json.dumps(data, indent=2, ensure_ascii=False))
        return 0 if data["status"] == "complete" else 1
    elif args.command == "demo":
        from robotouch.demo import run_demo

        data = run_demo(args.output, policy=args.policy)
    elif args.command == "model-config":
        from robotouch.models import native_config_schema

        try:
            data = native_config_schema(args.model)
        except ValueError as exc:
            parser.error(str(exc))
    elif args.command == "report":
        from robotouch.report import read_report

        try:
            data = read_report(args.run)
        except (OSError, ValueError, KeyError, TypeError) as exc:
            parser.error(str(exc))
    elif args.command == "capabilities":
        from robotouch.models import NATIVE_ADAPTERS

        data = {
            "native_policy_adapters": sorted(NATIVE_ADAPTERS),
            "faults": "Clean + F1-F7 + T1-T3 + C1-C2 + A1-A2",
            "native_adapter_evidence": "CPU fake-runtime parity tests; not full all-task serving",
            "public_episode_loop": "CPU synthetic step/chunk; one observation per action",
            "resource_cleanup": "current-UID Linux guardian; root/non-root supported, systemd optional; GPU/model qualification is separate",
            "default_identity": "current UID and groups; no ACL changes or account provisioning",
            "runtime_profiles": "shared worker/probe JSON and explicit per-process Python environments",
            "supervised_batch": "shared node/fleet execution; synthetic, engineering, and explicit live recorded-fact acceptance; not independent scientific qualification",
            "offline_report": "synthetic receipt integrity only; not a real-model scorer",
            "offline_scoring": "independently revalidated publication outcomes; paired statistics and missing-data bounds; no physical success or raw tensor rejudgment",
            "live_gpu_launch": "not_qualified",
            "tensor_witness_all_models": "not_qualified",
            "legacy_result_import": "not_implemented",
            "historical_exclusion": "pinned read-only accepted index, exact protocol only; no ledger import or evidence promotion",
            "public_release": "not_ready",
        }
    else:
        from robotouch.protocol import FrozenProtocol

        protocol = FrozenProtocol.load(args.protocol)
        if args.command == "inspect":
            data = {
                "protocol_sha256": protocol.sha256,
                "groups": len(protocol.group_keys()),
                "conditions_per_group": len(protocol.document["conditions"]),
                "evidence_tier": protocol.document["evidence_tier"],
            }
        else:
            from robotouch.ledger import Ledger

            if not args.ledger.is_file():
                parser.error("ledger does not exist; refusing an empty status database")
            with Ledger(args.ledger, protocol, readonly=True) as ledger:
                data = ledger.snapshot()
    print(json.dumps(data, indent=2, ensure_ascii=False))
    return 0


def _batch_command(args: argparse.Namespace) -> dict:
    """IO-only CLI composition; planning, accounting and execution stay separate."""
    from robotouch.artifacts import read_json, write_json
    from robotouch.batch_records import (
        batch_metrics,
        merge_batch_sources,
        read_batch_source,
    )
    from robotouch.continuation import AcceptedIndex, build_recovery_fleet
    from robotouch.planning import build_batch_fleet
    from robotouch.protocol import FrozenProtocol, GroupKey

    if args.command == "batch-snapshot":
        data = read_batch_source(args.plan, args.ledger)
    elif args.command == "batch-summary":
        data = batch_metrics(
            merge_batch_sources(read_json(path) for path in args.source)
        )
    else:
        config = read_json(args.config)
        records = (
            merge_batch_sources(read_json(path) for path in args.source)
            if args.source
            else None
        )
        parent = args.config.resolve().parent
        if args.command == "batch-plan":
            if "protocol_path" in config:
                if "protocol" in config:
                    raise ValueError(
                        "choose inline protocol or protocol_path, not both"
                    )
                config["protocol"] = FrozenProtocol.load(
                    parent / config.pop("protocol_path")
                ).document
            index = None
            if records is not None:
                index = AcceptedIndex.from_dict(
                    records["accepted_index"]["index"],
                    expected_sha256=records["accepted_index"]["sha256"],
                )
                pending = set(
                    index.pending(
                        FrozenProtocol.from_dict(config["protocol"]).group_keys()
                    )
                )
                if any(
                    GroupKey(**attempt["binding"]["key"]) in pending
                    for attempt in records["attempts"]
                ):
                    raise ValueError(
                        "existing unaccepted attempts require batch-recover, not fresh planning"
                    )
            bundle = build_batch_fleet(config, accepted_index=index)
        else:
            if "fleet_path" in config:
                if "fleet" in config:
                    raise ValueError("choose inline fleet or fleet_path, not both")
                config["fleet"] = read_json(parent / config.pop("fleet_path"))
            bundle = build_recovery_fleet(records, config)
        return _write_batch_bundle(args.output, bundle)
    if args.output is not None:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        write_json(args.output, data)
    return data


def _write_batch_bundle(output: Path, bundle: dict) -> dict:
    from robotouch.artifacts import write_json

    output = output.resolve()
    output.mkdir(mode=0o700, parents=True, exist_ok=False)
    manifest = {key: value for key, value in bundle.items() if key != "fleet"}
    manifest["nodes"] = []
    if bundle["fleet"] is not None:
        write_json(output / "fleet.json", bundle["fleet"])
        for i, node in enumerate(bundle["fleet"]["nodes"]):
            path = output / "nodes" / str(i) / "plan.json"
            path.parent.mkdir(mode=0o700, parents=True)
            write_json(path, node["plan"])
            manifest["nodes"].append(
                {
                    "node_id": node["plan"]["node_id"],
                    "local_plan": str(path),
                    "remote_plan": node["plan_path"],
                    "control_dir": node.get("control_dir"),
                }
            )
    write_json(output / "manifest.json", manifest)
    return {
        **manifest,
        "output": str(output),
        "fleet_path": str(output / "fleet.json")
        if bundle["fleet"] is not None
        else None,
    }


if __name__ == "__main__":
    raise SystemExit(main())
