"""Exercise prepare's real path/routing writes with synthetic assets only.

Protocol compilation and deployment validation are boundary spies: this tests
portable layout propagation, not scientific protocol validity or deployment.
"""

import importlib.util
import json
from argparse import Namespace
from copy import deepcopy
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace

import pytest


@dataclass(frozen=True)
class SyntheticRequest:
    base_system_id: str


@dataclass(frozen=True)
class SyntheticProtocol:
    document: dict
    sha256: str = "f" * 64

    @classmethod
    def from_dict(cls, document: dict) -> "SyntheticProtocol":
        return cls(deepcopy(document))


@pytest.mark.parametrize("exempt_node", ["gateway", "worker"])
@pytest.mark.parametrize("fixed_normalization", [False, True])
def test_prepare_propagates_portable_roots_and_preserves_exempt_route(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    exempt_node: str,
    fixed_normalization: bool,
) -> None:
    source = (
        Path(__file__).resolve().parents[1]
        / "examples/deployment/prepare_noise_batch.py"
    )
    spec = importlib.util.spec_from_file_location("portable_preparation_test", source)
    preparation = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(preparation)

    template, inputs, output = (
        tmp_path / "synthetic-template",
        tmp_path / "synthetic-inputs",
        tmp_path / "portable-lineage",
    )
    task, seed = "synthetic_task", 17
    node_ids = ("gateway", "worker")
    request = {
        "task_id": task,
        "checkpoint_sha256": "a" * 64,
        "config_sha256": "b" * 64,
        "base_system_id": "synthetic-model",
    }
    request_path = inputs / "tasks" / task / "control/seed-1/request.json"
    preparation.save(request_path, request)
    preparation.save(
        inputs / "tasks" / task / "control/rest-reference.json", {"synthetic": True}
    )
    protocol = {
        "tasks": [task],
        "seeds": [1],
        "semantics": {
            "component_cases": [
                {
                    "seed": 1,
                    "options": {"request_sha256": preparation.digest(request_path)},
                    "group_session": {},
                    "rest_reference": {},
                }
            ],
            "rest_reference_sha256": "c" * 64,
            "manifests": {
                "F1-s5": {
                    "stop_index": 12,
                    "parameters": {"sample_period_s": 0.1},
                    "operator_seed": 0,
                    "sensor_slots": ["left", "right"],
                },
                "F3-s5": {
                    "parameters": {"spatial_calibration": {"synthetic": True}},
                    "operator_seed": 0,
                },
                "F6-s5": {"parameters": {}, "operator_seed": 0},
            },
        },
    }
    queue = {
        "contexts": [
            {
                "protocol": protocol,
                "profiles": {
                    node: {"binding_defaults": {}, "factory": "synthetic"}
                    for node in node_ids
                },
            }
        ],
        "nodes": {node: {"lanes": [{"gpu": 0}]} for node in node_ids},
    }
    preparation.save(template / "queue.json", queue)
    fleet = {
        "queue": queue,
        "nodes": [
            {
                "plan": {"node_id": node},
                "pythonpath": ["/old/source/src"],
                "ssh": {"host": node, "port": 22, "proxy_jump": f"old-{node}.example"},
            }
            for node in node_ids
        ],
    }
    preparation.save(template / "fleet.json", fleet)
    for node in node_ids:
        preparation.save(
            template / "nodes" / node / "runtime.json",
            {
                "worker": {
                    "python": "/usr/bin/python3",
                    "pythonpath": ["/old/src", "/old/deployment", "/keep/vendor"],
                    "working_directory": "/old/work",
                    "environment": {"LINEAGE": template.name},
                },
            },
        )
        preparation.save(
            template / "nodes" / node / "environment.json", {"synthetic": True}
        )
    contract_path, models_path = tmp_path / "contract.json", tmp_path / "models.json"
    preparation.save(
        contract_path,
        {
            "fault_timing": {"start_index": 5},
            "formal_profile": "synthetic-profile",
            "live_conditions": [
                {"label": "Clean", "operator": None},
                {"label": "F1-s5", "operator": "synthetic"},
            ],
        },
    )
    preparation.save(models_path, {task: request})
    normalization_revision = "uint8_fixed_255_v1" if fixed_normalization else None
    normalization_pin = {
        "path": "/srv/independent-native/server.py",
        "sha256": "a" * 64,
        "base_sha256": "b" * 64,
    }
    pin_path = tmp_path / "normalization-source.json"
    preparation.save(pin_path, normalization_pin)
    originals = {path: path.read_bytes() for path in tmp_path.rglob("*.json")}

    source_sha, package = "d" * 64, "synthetic-package"

    def snapshot(_repo: Path, path: Path) -> tuple[str, str]:
        path.write_bytes(b"synthetic source archive; never deployed")
        return source_sha, package

    plans, checked_fleets, checked_queues, deployment_requests = [], [], [], []

    def build_plan(protocol: SyntheticProtocol, **kwargs: object) -> dict:
        plans.append({"protocol": protocol, **kwargs})
        return plans[-1]

    def build_queue(plans: list[dict], *, lineage: str, fresh: bool) -> dict:
        assert lineage == output.name and fresh is True
        return {
            "nodes": {
                plan["binding_defaults"]["host"]: plan["infrastructure"]
                for plan in plans
            },
            "groups": [{"synthetic": True}],
        }

    monkeypatch.setattr(preparation, "snapshot", snapshot)
    monkeypatch.setattr(
        preparation,
        "load_live_univtac_request",
        lambda path: SyntheticRequest("synthetic-model"),
    )
    monkeypatch.setattr(
        preparation, "expected_model_config_sha256", lambda request, digest: digest
    )
    monkeypatch.setattr(
        preparation,
        "rest_reference_from_dict",
        lambda document: SimpleNamespace(sha256="c" * 64),
    )
    monkeypatch.setattr(
        preparation,
        "noise_protocol_variants",
        lambda document, contract, inputs: [document],
    )
    monkeypatch.setattr(preparation, "FrozenProtocol", SyntheticProtocol)
    monkeypatch.setattr(preparation, "build_engineering_supervised_plan", build_plan)
    monkeypatch.setattr(preparation, "build_shared_queue", build_queue)
    monkeypatch.setattr(preparation, "validate_queue", checked_queues.append)
    monkeypatch.setattr(preparation, "validate_fleet", checked_fleets.append)
    monkeypatch.setattr(preparation, "prepare_deployment", deployment_requests.append)
    result = preparation.prepare(
        Namespace(
            output=output,
            template=template,
            inputs=inputs,
            contract=contract_path,
            model_identities=models_path,
            seed_start=seed,
            test_rollouts=1,
            port=28000,
            remote_outputs="/srv/portable outputs",
            remote_source_root="/opt/portable sources",
            remote_state_root="/var/lib/portable state",
            proxy_jump="new-jump.example",
            proxy_jump_exclude_node=[exempt_node],
            normalization_revision=normalization_revision,
            normalization_source=pin_path if fixed_normalization else None,
        )
    )

    def read(path: Path) -> dict:
        return json.loads(path.read_text())

    written_queue = read(output / "queue.json")
    written_fleet = read(output / "fleet.json")
    deployment = read(output / "deployment.json")
    remote = f"/srv/portable outputs/{output.name}"
    source_root = f"/opt/portable sources/{source_sha}"
    assert result["seeds"] == [seed]
    assert result["source_sha256"] == source_sha
    assert read(output / "manifest.json")["remote_output_root"] == remote
    expected_revision = normalization_revision or "legacy_chunk_max_v0"
    expected_source = normalization_pin if fixed_normalization else None
    assert read(output / "manifest.json")["normalization_revision"] == expected_revision
    assert read(output / "manifest.json")["normalization_source"] == expected_source
    for plan in plans:
        options = plan["protocol"].document["semantics"]["component_cases"][0][
            "options"
        ]
        assert options["normalization_revision"] == expected_revision
        assert options["normalization_source"] == expected_source
    assert len(plans) == 2
    assert checked_queues == [written_queue]
    assert checked_fleets == [fleet, written_fleet]
    assert deployment_requests == [output / "deployment.json"]
    for node, entry in zip(node_ids, written_fleet["nodes"], strict=True):
        state = f"/var/lib/portable state/{output.name}/{node}"
        infra = written_queue["nodes"][node]
        assert infra["controller_state"] == state
        assert infra["exchange_dir"] == f"{remote}/nodes/{node}/exchange_dir"
        assert infra["artifact_store"] == f"{remote}/nodes/{node}/artifact_store"
        runtime = read(output / "nodes" / node / "runtime.json")
        assert runtime["worker"]["working_directory"] == f"{remote}/nodes/{node}"
        assert runtime["worker"]["pythonpath"] == [
            f"{source_root}/{package}/src",
            f"{source_root}/{package}/examples/deployment",
            "/keep/vendor",
        ]
        assert read(output / "nodes" / node / "environment.json")["runtime"] == runtime
        assert entry["pythonpath"] == [f"{source_root}/{package}/src"]
        assert entry["plan"]["controller_state"] == state
        assert entry["plan"]["token_file"] == f"{remote}/nodes/{node}/node-token"
        assert entry["plan_path"] == f"{remote}/nodes/{node}/plan.json"
        assert entry["runtime_path"] == f"{remote}/nodes/{node}/runtime.json"
        assert entry["ssh"]["proxy_jump"] == (
            f"old-{node}.example" if node == exempt_node else "new-jump.example"
        )
        assert [
            archive["remote"] for archive in deployment["nodes"][node]["archives"]
        ] == [remote, source_root]
    generated = read(output / "tasks" / task / "control" / f"seed-{seed}/request.json")
    assert (
        generated["output_dir"]
        == f"{remote}/tasks/{task}/control/seed-{seed}/unused-output"
    )
    assert (
        generated["runtime_dir"]
        == f"{remote}/tasks/{task}/control/seed-{seed}/unused-runtime"
    )
    assert {path: path.read_bytes() for path in originals} == originals
