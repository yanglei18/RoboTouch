"""Prepare a new N0 cohort using the shared compiler/planner/deployer.

This command only writes a new local lineage. Existing requests, references,
plans and results are read-only. Deployment and execution use the public CLI.
"""

from __future__ import annotations

import argparse
import gzip
import hashlib
import io
import secrets
import tarfile
from copy import deepcopy
from dataclasses import replace
from pathlib import Path, PurePosixPath
from typing import Any

from robotouch import __version__
from robotouch.artifacts import read_json, write_json
from robotouch.coordinator import validate_queue
from robotouch.deployment import _install_file, prepare_deployment
from robotouch.fleet import validate_fleet
from robotouch.integrations.univtac_requests import load_live_univtac_request
from robotouch.integrations.univtac_requests.identity import (
    expected_model_config_sha256,
)
from robotouch.integrations.univtac_requests.loading import backend_config_for_request
from robotouch.integrations.univtac_requests.trials import system_manifest_hash
from robotouch.kernel.fault_timing import (
    ZERO_ONE_ONSET_DERIVATION,
    resolve_start_index,
)
from robotouch.model_support.action_specs import EE8_ACTION_SPEC
from robotouch.model_support.n0_normalization import (
    LEGACY_NORMALIZATION,
    NORMALIZATION_REVISIONS,
    UINT8_NORMALIZATION,
    validate_normalization_selection,
)
from robotouch.noise_baseline import (
    require_baseline_contract,
    require_baseline_protocol,
)
from robotouch.noise_contract import (
    CHALLENGE_FORMAL_CONTRACT_SCHEMA,
    VISIBLE_FORMAL_CONTRACT_SCHEMA,
    materialize_noise_contract,
)
from robotouch.observation_archive import rest_reference_from_dict
from robotouch.planning import build_engineering_supervised_plan, build_shared_queue
from robotouch.protocol import FrozenProtocol, content_hash


def digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def remote_directory(value: str | PurePosixPath | None) -> PurePosixPath:
    """Validate an explicit Linux destination without resolving it on this host."""
    if isinstance(value, PurePosixPath):
        value = str(value)
    if not isinstance(value, str) or not value or "\\" in value:
        raise ValueError("remote directory must be a canonical absolute POSIX path")
    path = PurePosixPath(value)
    if (
        not path.is_absolute()
        or path == PurePosixPath("/")
        or value.startswith("//")
        or ".." in path.parts
        or str(path) != value
        or any(ord(char) < 32 or ord(char) == 127 for char in value)
    ):
        raise ValueError(
            "remote directory must be a canonical non-root absolute POSIX path"
        )
    return path


def save(path: Path, value: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    write_json(path, value)


def load_template_fleet(template: Path, queue: dict, path: Path | None = None) -> dict:
    """Read a matching historical fleet, without resuming or editing it."""
    if path is None:
        path = template / "fleet.json"
        if not path.exists():
            path = template / "fleet-controller-resume.json"
    fleet = read_json(path, max_bytes=32 * 1024**2)
    validate_fleet(fleet)
    if content_hash(fleet.get("queue")) != content_hash(queue):
        raise ValueError("template fleet does not match the template queue")
    return fleet


def availability_system_id(system_id: str, profile: str) -> str:
    """Replace only a registered historical suffix; never stack wrapper names."""
    for previous in (
        "s5_index0_availability_v1",
        "s5_index0_availability_v2",
        "s5_index5_availability_v1",
    ):
        suffix = f"-{previous}"
        if system_id.endswith(suffix):
            return system_id[: -len(suffix)] + "-" + profile
    return system_id + "-" + profile


def noise_protocol_variants(
    document: dict, contract: dict, materialization_inputs: dict
) -> list[dict]:
    """Freeze draws during preparation using ordinary singleton protocols.

    Keeping the existing manifests field means workers, retries and independent
    validators all read the same concrete manifest without a runtime selector.
    Fixed onset retains the original multi-seed protocol representation.
    """
    choices = contract["fault_timing"]["start_index"]
    random_onset = isinstance(choices, (list, tuple))
    if len(document["tasks"]) != 1:
        raise ValueError("noise protocol preparation requires exactly one task")
    task = document["tasks"][0]
    seeds = document["seeds"]
    if (
        not seeds
        or any(type(seed) is not int or seed < 0 for seed in seeds)
        or len(set(seeds)) != len(seeds)
    ):
        raise ValueError("cohort seeds must be nonempty, unique non-negative integers")
    variants = []
    for seed in seeds if random_onset else [None]:
        variant = deepcopy(document)
        semantics = variant["semantics"]
        semantics.pop("fault_onset_sampling", None)
        if seed is not None:
            variant["id"] = f"{document['id']}-seed-{seed}"
            variant["seeds"] = [seed]
            semantics["component_cases"] = [
                case for case in semantics["component_cases"] if case["seed"] == seed
            ]
            if not semantics["component_cases"]:
                raise ValueError(f"missing component case for seed {seed}")
            semantics["condition_order_by_seed"] = {
                str(seed): semantics["condition_order_by_seed"][str(seed)]
            }
        manifests = materialize_noise_contract(
            contract,
            **materialization_inputs,
            onset_task=task if random_onset else None,
            onset_seed=seed,
        )
        semantics["manifests"] = {
            label: manifest.to_dict() if manifest else None
            for label, manifest in manifests.items()
        }
        semantics["availability_noise_contract_sha256"] = content_hash(contract)
        if seed is not None:
            semantics["fault_onset_sampling"] = {
                "mode": "uniform_zero_one_v1",
                "derivation": ZERO_ONE_ONSET_DERIVATION,
                "task": task,
                "seed": seed,
                "candidates": list(choices),
                "start_index": resolve_start_index(
                    choices,
                    task=task,
                    seed=seed,
                    stop=materialization_inputs["observation_horizon"],
                ),
            }
        variants.append(variant)
    return variants


def snapshot(repo: Path, output: Path) -> tuple[str, str]:
    package = f"robotouch-{__version__}"
    stream = io.BytesIO()
    candidates: list[Path] = []
    for directory in ("src", "examples/deployment", "examples/protocols"):
        candidates.extend(
            p
            for p in (repo / directory).rglob("*")
            if p.is_file() and "__pycache__" not in p.parts and p.suffix != ".pyc"
        )
    candidates.extend(
        repo / name
        for name in (
            "pyproject.toml",
            "README.md",
            "LICENSE",
            "NOTICE",
            "THIRD_PARTY_NOTICES.md",
        )
    )
    with tarfile.open(fileobj=stream, mode="w", format=tarfile.PAX_FORMAT) as archive:
        for path in sorted(candidates):
            data = path.read_bytes()
            item = tarfile.TarInfo(f"{package}/{path.relative_to(repo)}")
            item.size, item.mode = len(data), 0o644
            archive.addfile(item, io.BytesIO(data))
    _install_file(output, gzip.compress(stream.getvalue(), mtime=0), 0o644)
    return digest(output), package


def batch_normalization_options(args: argparse.Namespace, contract: dict) -> dict:
    """Freeze an explicit source selection; no asset rewriting or deployment."""
    revision = getattr(args, "normalization_revision", None) or LEGACY_NORMALIZATION
    source_file = getattr(args, "normalization_source", None)
    source = read_json(source_file) if source_file is not None else None
    response_v2 = any(
        condition.get("registry") == "optical_raw_response_v2"
        for condition in contract["live_conditions"]
    )
    if response_v2 and revision != UINT8_NORMALIZATION:
        raise ValueError(
            "The default RoboTouch protocol requires explicit "
            "--normalization-revision uint8_fixed_255_v1"
        )
    validate_normalization_selection(revision, source, require_source=True)
    return {"normalization_revision": revision, "normalization_source": source}


def prepare(args: argparse.Namespace) -> dict:
    root = args.output.resolve()
    repo = Path(__file__).resolve().parents[2]
    historical_runs = repo / "runs"
    if historical_runs.is_symlink() and root.is_relative_to(historical_runs.resolve()):
        raise ValueError("new output must not be inside the historical runs symlink")
    if args.seed_start < 0 or args.test_rollouts < 1:
        raise ValueError("seed-start must be non-negative and test-rollouts positive")
    if not 1 <= args.port <= 65535:
        raise ValueError("coordinator port must be in 1..65535")
    original = read_json(args.template / "queue.json", max_bytes=32 * 1024**2)
    template_tasks = [context["protocol"]["tasks"] for context in original["contexts"]]
    if (
        not template_tasks
        or any(len(tasks) != 1 for tasks in template_tasks)
        or len({tasks[0] for tasks in template_tasks}) != len(template_tasks)
    ):
        raise ValueError("template requires exactly one protocol context per task")
    if args.port + 99 + len(template_tasks) * args.test_rollouts > 65535:
        raise ValueError("per-seed service ports exceed 65535")
    remote_outputs = remote_directory(getattr(args, "remote_outputs", None))
    remote_source_root = remote_directory(getattr(args, "remote_source_root", None))
    remote_state_root = remote_directory(getattr(args, "remote_state_root", None))
    excluded_jump_nodes = set(getattr(args, "proxy_jump_exclude_node", []) or [])
    if excluded_jump_nodes - original["nodes"].keys():
        raise ValueError("proxy-jump-exclude-node must name a template node")
    if excluded_jump_nodes and not args.proxy_jump:
        raise ValueError("proxy-jump-exclude-node requires --proxy-jump")
    old_fleet = load_template_fleet(
        args.template, original, getattr(args, "template_fleet", None)
    )
    if args.contract is None:
        from robotouch import load_default_contract

        contract = load_default_contract()
    else:
        contract = read_json(args.contract)
        require_baseline_contract(contract)
    normalization = batch_normalization_options(args, contract)
    random_onset = isinstance(contract["fault_timing"]["start_index"], (list, tuple))
    model_identities = read_json(args.model_identities)
    seeds = list(range(args.seed_start, args.seed_start + args.test_rollouts))
    # New batches must inherit the approved task-bound noise, not an arbitrary
    # historical template. This gate never participates in historical loading.
    for context in original["contexts"]:
        require_baseline_protocol({**context["protocol"], "seeds": seeds})
    root.mkdir()  # no overwrite/resume ambiguity: execution uses a new lineage
    remote = remote_outputs / root.name
    source_sha, package = snapshot(repo, root / "source.tar.gz")
    source_root = remote_source_root / source_sha
    source_package = source_root / package
    bridge_sha = digest(repo / "examples/deployment/legacy_n0.py")
    session_sha = digest(repo / "src/robotouch/integrations/univtac.py")
    runtime_factory_sha = digest(repo / "src/robotouch/qualification_runtime.py")
    runtimes, environments = {}, {}
    for node in original["nodes"]:
        runtime = deepcopy(read_json(args.template / "nodes" / node / "runtime.json"))
        worker = runtime["worker"]
        worker["pythonpath"][:2] = [
            str(source_package / "src"),
            str(source_package / "examples/deployment"),
        ]
        worker["working_directory"] = str(remote / "nodes" / node)
        worker["environment"] = {
            key: value.replace(args.template.name, root.name)
            for key, value in worker["environment"].items()
        }
        environment = deepcopy(
            read_json(args.template / "nodes" / node / "environment.json")
        )
        environment["runtime"] = runtime
        save(root / "nodes" / node / "runtime.json", runtime)
        save(root / "nodes" / node / "environment.json", environment)
        runtimes[node], environments[node] = runtime, environment
    plans, preserved = [], []
    catalog: dict[str, Any] = {}
    noise_baseline_receipts: dict[str, Any] = {}
    fault_names = [c["label"] for c in contract["live_conditions"] if c["operator"]]
    for ordinal, context in enumerate(original["contexts"]):
        old = context["protocol"]
        task = old["tasks"][0]
        case_template = deepcopy(old["semantics"]["component_cases"][0])
        request_path = (
            args.inputs
            / "tasks"
            / task
            / "control"
            / f"seed-{case_template['seed']}"
            / "request.json"
        )
        if digest(request_path) != case_template["options"]["request_sha256"]:
            raise ValueError(f"template request hash mismatch: {task}")
        template_request = read_json(request_path)
        typed_template_request = load_live_univtac_request(request_path)
        identity = model_identities[task]
        if (
            identity["task_id"] != template_request["task_id"]
            or identity["checkpoint_sha256"] != template_request["checkpoint_sha256"]
        ):
            raise ValueError(f"original model identity mismatch: {task}")
        expected_old = expected_model_config_sha256(
            typed_template_request, identity["config_sha256"]
        )
        if expected_old != template_request["config_sha256"]:
            raise ValueError(f"original config wrapper mismatch: {task}")
        reference_path = args.inputs / "tasks" / task / "control/rest-reference.json"
        reference_document = read_json(reference_path, max_bytes=32 * 1024**2)
        reference = rest_reference_from_dict(reference_document)
        if (
            reference is None
            or reference.sha256 != old["semantics"]["rest_reference_sha256"]
        ):
            raise ValueError(f"rest reference mismatch: {task}")
        save(root / "tasks" / task / "control/rest-reference.json", reference_document)
        old_manifests = old["semantics"]["manifests"]
        first = old_manifests["F1-s5"]
        materialization_inputs = {
            "observation_horizon": first["stop_index"],
            "sample_period_s": (
                backend_config_for_request(typed_template_request).dense_observation_period_s
                if contract.get("schema") in {VISIBLE_FORMAL_CONTRACT_SCHEMA, CHALLENGE_FORMAL_CONTRACT_SCHEMA}
                else first["parameters"]["sample_period_s"]
            ),
            "operator_seed": {
                label: m["operator_seed"] for label, m in old_manifests.items() if m
            },
            "sensor_slots": tuple(first["sensor_slots"]),
            "rest_reference_sha256": reference.sha256,
            "spatial_calibration": old_manifests["F3-s5"]["parameters"][
                "spatial_calibration"
            ],
            "f6_missing_history_policy": old_manifests["F6-s5"]["parameters"].get(
                "missing_history_policy"
            ),
        }
        cases, orders = [], {}
        for index, seed in enumerate(seeds):
            control = remote / "tasks" / task / "control" / f"seed-{seed}"
            request = deepcopy(template_request)
            request.update(
                initial_seed=seed,
                exogenous_seed=seed,
                output_dir=str(control / "unused-output"),
                runtime_dir=str(control / "unused-runtime"),
            )
            request["base_system_id"] = availability_system_id(
                request["base_system_id"], contract["formal_profile"]
            )
            request["config_sha256"] = expected_model_config_sha256(
                replace(
                    typed_template_request, base_system_id=request["base_system_id"]
                ),
                identity["config_sha256"],
            )
            request["base_system_manifest_sha256"] = system_manifest_hash(
                request["base_system_id"],
                request["checkpoint_sha256"],
                request["config_sha256"],
                EE8_ACTION_SPEC,
            )
            local_request = (
                root / "tasks" / task / "control" / f"seed-{seed}/request.json"
            )
            save(local_request, request)
            load_live_univtac_request(local_request)
            case = deepcopy(case_template)
            case.update(seed=seed, factory_sha256=bridge_sha)
            case["options"].update(
                **normalization,
                request=str(control / "request.json"),
                request_sha256=digest(local_request),
                port=args.port + 100 + ordinal * args.test_rollouts + index,
            )
            case["group_session"]["factory_sha256"] = session_sha
            case["rest_reference"].update(
                factory_sha256=bridge_sha,
                options={
                    "path": str(remote / "tasks" / task / "control/rest-reference.json")
                },
            )
            cases.append(case)
            offset = seed % len(fault_names)
            orders[str(seed)] = ["Clean", *fault_names[offset:], *fault_names[:offset]]
        document = deepcopy(old)
        document.update(id=f"{root.name}-{task}", seeds=seeds)
        document["semantics"].update(
            component_cases=cases,
            condition_order_by_seed=orders,
        )
        protocols = []
        for variant in noise_protocol_variants(document, contract, materialization_inputs):
            noise_baseline_receipts[task] = require_baseline_protocol(variant)
            protocols.append(FrozenProtocol.from_dict(variant))
        if random_onset:
            catalog[task] = {"seeds": {}}
            for protocol in protocols:
                seed = protocol.document["seeds"][0]
                save(
                    root / "tasks" / task / "protocols" / f"seed-{seed}.json",
                    protocol.document,
                )
                catalog[task]["seeds"][str(seed)] = {
                    "sha256": protocol.sha256,
                    "protocol": protocol.document,
                }
        else:
            protocol = protocols[0]
            save(root / "tasks" / task / "protocol.json", protocol.document)
            catalog[task] = {"sha256": protocol.sha256, "protocol": protocol.document}
        preserved.append(
            {
                "task": task,
                "checkpoint_sha256": template_request["checkpoint_sha256"],
                "rest_reference_sha256": reference.sha256,
                "original_protocol_sha256": FrozenProtocol.from_dict(old).sha256,
            }
        )
        for node, original_infra in original["nodes"].items():
            infra = deepcopy(original_infra)
            for field in ("validator", "validator_sha256", "lanes", "handoff_sources"):
                infra.pop(field, None)
            infra.update(
                controller_state=str(remote_state_root / root.name / node),
                exchange_dir=str(remote / "nodes" / node / "exchange_dir"),
                artifact_store=str(remote / "nodes" / node / "artifact_store"),
            )
            profile = deepcopy(context["profiles"][node])
            defaults = profile["binding_defaults"]
            defaults.update(
                host=node,
                runner_path=runtimes[node]["worker"]["python"],
                source_sha256=source_sha,
                adapter_sha256=bridge_sha,
                environment_sha256=content_hash(environments[node]),
            )
            if profile.get("user"):
                defaults["user"] = profile["user"]
            placements = [
                {
                    "model": "n0_twam",
                    "task": task,
                    "seed": seed,
                    "attempt_id": f"template-{root.name}-{task}-{seed}-{node}",
                    **original_infra["lanes"][index % len(original_infra["lanes"])],
                }
                for index, seed in enumerate(seeds)
            ]
            for protocol in protocols:
                # Preserve each seed's original cohort ordinal/lane assignment;
                # enumerating singleton seeds would collapse every job to lane 0.
                plans.append(
                    build_engineering_supervised_plan(
                        protocol,
                        infrastructure=infra,
                        placements=[
                            p
                            for p in placements
                            if p["seed"] in protocol.document["seeds"]
                        ],
                        binding_defaults=defaults,
                        factory=profile["factory"],
                        factory_sha256=runtime_factory_sha,
                    )
                )
    queue = build_shared_queue(plans, lineage=root.name, fresh=True)
    validate_queue(queue)
    save(root / "queue.json", queue)
    save(root / "noise-contract.json", contract)
    save(
        root / "protocol-catalog.json",
        {
            "schema": "robotactile.protocol-catalog.v2"
            if random_onset
            else "robotactile.protocol-catalog.v1",
            "tasks": catalog,
        },
    )
    manifest = {
        "schema": "robotactile.authorized-fresh-batch.v1",
        "lineage": root.name,
        "parent_lineage": args.template.name,
        "template_queue_file_sha256": digest(args.template / "queue.json"),
        "template_fleet_sha256": content_hash(old_fleet),
        "model_identities_file_sha256": digest(args.model_identities),
        "source_sha256": source_sha,
        "noise_contract_sha256": content_hash(contract),
        "noise_baseline": noise_baseline_receipts,
        "queue_sha256": content_hash(queue),
        "tasks": list(catalog),
        "seeds": seeds,
        "planned_groups": len(queue["groups"]),
        "planned_rollouts": len(queue["groups"]) * len(contract["live_conditions"]),
        "historical_accepted_imported": 0,
        "formal_results_added": 0,
        "authorization": "Prepared from the caller-selected contract and cohort; preparation is not launch authorization. Previous results kept read-only.",
        "preserved_task_inputs": preserved,
        "remote_output_root": str(remote),
        **normalization,
    }
    if random_onset:
        manifest["fault_onset_sampling"] = {
            "mode": "uniform_zero_one_v1",
            "derivation": ZERO_ONE_ONSET_DERIVATION,
            "candidates": [0, 1],
            "scope": "one frozen draw per task/seed, shared by all conditions",
            "selected_by_task_seed": {
                task: {
                    seed: entry["protocol"]["semantics"]["fault_onset_sampling"][
                        "start_index"
                    ]
                    for seed, entry in info["seeds"].items()
                }
                for task, info in catalog.items()
            },
        }
    save(root / "manifest.json", manifest)
    tokens = {node: secrets.token_urlsafe(32) for node in queue["nodes"]}
    save(root / "control/node-tokens.json", tokens)
    (root / "control").chmod(0o700)
    (root / "control/node-tokens.json").chmod(0o600)
    nodes, declarations = [], {}
    for template in old_fleet["nodes"]:
        node = template["plan"]["node_id"]
        envelope = {
            "schema": "robotactile.queue-node.v1",
            "node_id": node,
            "queue_sha256": content_hash(queue),
            "coordinator_url": f"http://127.0.0.1:{args.port}",
            "token_file": str(remote / "nodes" / node / "node-token"),
            "controller_state": queue["nodes"][node]["controller_state"],
            "planned_groups": len(queue["groups"]),
        }
        save(root / "nodes" / node / "plan.json", envelope)
        _install_file(
            root / "nodes" / node / "node-token", tokens[node].encode(), 0o600
        )
        fleet_node = deepcopy(template)
        fleet_node.update(
            plan=envelope,
            plan_path=str(remote / "nodes" / node / "plan.json"),
            runtime_path=str(remote / "nodes" / node / "runtime.json"),
            runtime_sha256=content_hash(runtimes[node]),
            coordinator_local_port=args.port,
        )
        fleet_node["pythonpath"][0] = str(source_package / "src")
        if args.proxy_jump and node not in excluded_jump_nodes:
            fleet_node["ssh"]["proxy_jump"] = args.proxy_jump
        nodes.append(fleet_node)
        stream = io.BytesIO()
        files = [
            root / "queue.json",
            root / "manifest.json",
            root / "noise-contract.json",
        ]
        files.extend((root / "tasks").rglob("*.json"))
        # deploy_fleet installs the pinned node plan itself; do not duplicate it.
        files.extend(
            path
            for path in (root / "nodes" / node).glob("*.json")
            if path.name != "plan.json"
        )
        files.append(root / "nodes" / node / "node-token")
        with tarfile.open(fileobj=stream, mode="w") as archive:
            for path in sorted(files):
                payload = path.read_bytes()
                item = tarfile.TarInfo(str(path.relative_to(root)))
                item.size, item.mode = (
                    len(payload),
                    0o600 if path.name == "node-token" else 0o644,
                )
                archive.addfile(item, io.BytesIO(payload))
        packed = root / "transfer" / f"{node}-inputs.tar.gz"
        _install_file(packed, gzip.compress(stream.getvalue(), mtime=0), 0o600)
        declarations[node] = {
            "archives": [
                {"local": str(packed), "remote": str(remote), "sha256": digest(packed)},
                {
                    "local": str(root / "source.tar.gz"),
                    "remote": str(source_root),
                    "sha256": source_sha,
                },
            ]
        }
    fleet = {
        "schema": "robotactile.queue-fleet.v1",
        "queue": queue,
        "nodes": nodes,
        "poll_s": 3,
        "command_timeout_s": 300,
    }
    validate_fleet(fleet)
    save(root / "fleet.json", fleet)
    save(
        root / "deployment.json",
        {
            "schema": "robotactile.fleet-deployment.v1",
            "fleet": "fleet.json",
            "nodes": declarations,
        },
    )
    prepare_deployment(root / "deployment.json")
    return {
        key: manifest[key]
        for key in (
            "lineage",
            "planned_groups",
            "planned_rollouts",
            "seeds",
            "source_sha256",
            "noise_contract_sha256",
        )
    }


def build_parser() -> argparse.ArgumentParser:
    """Parse only; neither help nor validation creates a lineage or connects SSH."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--template", type=Path, required=True)
    parser.add_argument(
        "--template-fleet",
        type=Path,
        help="Explicit historical fleet file; must match the template queue",
    )
    parser.add_argument("--inputs", type=Path, required=True)
    parser.add_argument(
        "--contract", type=Path,
        help="Optional JSON copy of the default RoboTouch protocol. Its content must match.",
    )
    parser.add_argument("--model-identities", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--seed-start", type=int, required=True)
    parser.add_argument("--test-rollouts", type=int, required=True)
    parser.add_argument("--port", type=int, required=True)
    parser.add_argument("--proxy-jump")
    parser.add_argument("--normalization-revision", choices=NORMALIZATION_REVISIONS)
    parser.add_argument(
        "--normalization-source", type=Path,
        help="Local JSON pin {path,sha256,base_sha256}; path selects an independently prepared native file on each target. Required for fixed255; does not deploy it.",
    )
    parser.add_argument(
        "--proxy-jump-exclude-node",
        action="append",
        default=[],
        help="Template node that must retain its existing SSH route; repeat as needed",
    )
    parser.add_argument(
        "--remote-outputs",
        type=remote_directory,
        required=True,
        help="Absolute POSIX parent directory for the new remote output lineage",
    )
    parser.add_argument(
        "--remote-source-root",
        type=remote_directory,
        required=True,
        help="Absolute POSIX parent for content-addressed remote source archives",
    )
    parser.add_argument(
        "--remote-state-root",
        type=remote_directory,
        required=True,
        help="Absolute POSIX parent for per-lineage controller state",
    )
    return parser


if __name__ == "__main__":
    import json

    parser = build_parser()
    print(json.dumps(prepare(parser.parse_args())))
