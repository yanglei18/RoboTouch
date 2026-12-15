"""CPU-only synthetic qualification. Never reports real-model/formal progress."""

from __future__ import annotations

import hashlib
import json
import platform
from dataclasses import asdict
from pathlib import Path

from robotactile.engine import EpisodeLimits, EpisodeSpec
from robotactile.kernel.constants import CORE_OPERATOR_IDS, REST_REFERENCE_OPERATOR_IDS
from robotactile.kernel.fixtures import (
    make_synthetic_episode,
    make_synthetic_rest_references,
)
from robotactile.kernel.manifests import FaultManifest, Observability
from robotactile.ledger import Ledger
from robotactile.model_support.closed_loop.contracts import PolicyEpisodeContext
from robotactile.protocol import FrozenProtocol, content_hash
from robotactile.results import ExecutionBinding
from robotactile.runner import run_group
from robotactile.synthetic import ChunkPolicy, StepPolicy, SyntheticBackend

# Keep the original alpha demo import usable; there is only one implementation.
SyntheticPolicy = StepPolicy


def _write_json(path: Path, value: object) -> str:
    """Exclusive artifact creation; interrupted writes fail checksum/read checks."""
    payload = (
        json.dumps(value, indent=2, sort_keys=True, allow_nan=False) + "\n"
    ).encode("utf-8")
    with path.open("xb") as stream:
        stream.write(payload)
    return hashlib.sha256(payload).hexdigest()


def synthetic_manifests() -> dict[str, FaultManifest | None]:
    """Existing development fixture doses, NOT a paper or active campaign config."""
    rest = make_synthetic_rest_references()
    manifests: dict[str, FaultManifest | None] = {"Clean": None}
    for operator in sorted(CORE_OPERATOR_IDS):
        parameters = (
            {"rest_reference_sha256": rest.sha256}
            if operator in REST_REFERENCE_OPERATOR_IDS
            else {}
        )
        if operator == "C2_frame_misregistration":
            parameters["realization"] = "registered_pixels"
        manifests[operator.split("_", 1)[0]] = FaultManifest(
            operator_id=operator,
            severity_level=3,
            operator_seed=23,
            start_index=4 if operator.startswith("T1_") else 3,
            stop_index=10 if operator.startswith("T1_") else 9,
            sensor_slots=("left", "right")
            if operator.startswith(("T3_", "C1_"))
            else ("left",),
            observability=Observability.DECLARED,
            parameters=parameters,
        )
    return manifests


class SyntheticRuntime:
    def __init__(self, protocol, binding):
        if protocol.document["evidence_tier"] != "synthetic":
            raise ValueError("synthetic runtime cannot serve offline/live campaigns")
        models = protocol.document["models"]
        profile = (
            "both"
            if len(models) == 2
            else "chunk"
            if models == ["synthetic-chunk-policy"]
            else "step"
        )
        if protocol.sha256 != demo_protocol(profile).sha256:
            raise ValueError(
                "synthetic runtime requires its exact development protocol"
            )
        self.binding = binding
        self.manifests = synthetic_manifests()
        self.policy_type = {
            "synthetic-policy": StepPolicy,
            "synthetic-chunk-policy": ChunkPolicy,
        }[binding.key.model]
        self.output = Path(binding.output_uri)

    def prepare_condition(self, condition: str) -> EpisodeSpec:
        initial = make_synthetic_episode()[0].observation
        context = PolicyEpisodeContext(
            initial.episode_id,
            self.binding.key.task,
            self.binding.key.seed,
            self.binding.key.seed,
            "Synthetic feedback fixture only",
            "qpos8_next_step",
        )
        return EpisodeSpec(
            context=context,
            limits=EpisodeLimits(max_actions=11, max_queries=11),
            backend_factory=lambda scope: SyntheticBackend(),
            policy_factory=lambda scope: self.policy_type(),
            fault=self.manifests[condition],
            rest_references=make_synthetic_rest_references(),
        )

    def close(self):
        # The public engine's ResourceScope owns all episode acquisitions.
        pass


def demo_protocol(policy: str = "step") -> FrozenProtocol:
    model_sets = {
        "step": ["synthetic-policy"],
        "chunk": ["synthetic-chunk-policy"],
        "both": ["synthetic-policy", "synthetic-chunk-policy"],
    }
    if policy not in model_sets:
        raise ValueError("policy must be step, chunk or both")
    manifests = synthetic_manifests()
    return FrozenProtocol.from_dict(
        {
            "schema": "robotactile.protocol.v1",
            "id": "synthetic-episode-qualification-v2",
            "evidence_tier": "synthetic",
            "models": model_sets[policy],
            "tasks": ["insert_HDMI"],
            "seeds": [1001],
            "conditions": {
                c: {
                    "unsupported_models": [],
                    "require_input_receipt": True,
                    "require_exposure": False,
                    "input_receipt_level": "policy_boundary",
                }
                for c in manifests
            },
            "acceptance": {
                "id": "complete-artifacts-v1",
                "model_terminals": ["timeout"],
                "min_observations": 1,
            },
            "semantics": {
                "fixture": "development-only-not-an-experiment",
                "backend": "synthetic-feedback-v1",
                "execution_contract": "one-observation-per-action-v1",
                "max_actions": 11,
                "max_queries": 11,
                "manifests": {
                    k: v.to_dict() if v else None for k, v in manifests.items()
                },
                "rest_reference_sha256": make_synthetic_rest_references().sha256,
            },
        }
    )


def run_demo(output: Path, *, policy: str = "step") -> dict[str, object]:
    protocol = demo_protocol(policy)
    # Refuse overwrite. Existing results are not considered a request to rerun.
    output.mkdir(parents=True, exist_ok=False)
    protocol_file_sha = _write_json(output / "protocol.json", protocol.document)
    root = Path(__file__).parent
    source_hash = content_hash(
        {
            p.relative_to(root).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in sorted(root.rglob("*.py"))
        }
    )
    groups = []
    with Ledger(output / "ledger.sqlite", protocol) as ledger:
        runs = []
        for key in protocol.group_keys():
            group_dir = output / key.model
            bound = ExecutionBinding(
                key,
                f"{key.model}-synthetic-one",
                "cpu-only",
                0,
                "robotactile.demo",
                str(group_dir.resolve()),
                source_hash,
                content_hash(
                    {
                        "python": platform.python_version(),
                        "platform": platform.platform(),
                    }
                ),
                content_hash({"model": key.model, "version": "synthetic-feedback-v1"}),
            )
            run = run_group(ledger, bound, SyntheticRuntime)
            runs.append(run)
            groups.append(
                {
                    "binding": asdict(bound),
                    "state": run.state,
                    "artifacts": {
                        r.condition: {
                            "path": f"{key.model}/{r.condition}.json",
                            "sha256": hashlib.sha256(
                                (group_dir / f"{r.condition}.json").read_bytes()
                            ).hexdigest(),
                        }
                        for r in run.results
                    },
                }
            )
        summary = {
            **ledger.snapshot(),
            "condition_count": sum(len(r.results) for r in runs),
            "run_state": "accepted"
            if all(r.state == "accepted" for r in runs)
            else "incomplete",
            "acceptance_errors": [error for r in runs for error in r.acceptance_errors],
            "warning": "Synthetic inputs and policy only; no real model, GPU, simulator, or formal result.",
        }
    _write_json(
        output / "artifacts.json",
        {
            "schema": "robotactile.synthetic-artifacts.v1",
            "protocol_file_sha256": protocol_file_sha,
            "protocol_sha256": protocol.sha256,
            "groups": groups,
        },
    )
    _write_json(output / "summary.json", summary)
    return summary
