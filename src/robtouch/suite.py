"""In-process, paired evaluation with the frozen task manifests. No scheduler."""

from __future__ import annotations

import json
from collections.abc import Callable, Iterable
from dataclasses import asdict, dataclass
from pathlib import Path
from uuid import uuid4

from robotactile import __version__, api
from robotactile.benchmark import FAULTS
from robotactile.kernel.rest_references import RestReferenceBundle
from robotactile.noise_baseline import require_baseline_protocol
from robotactile.observation_archive import rest_reference_from_dict
from robotactile.protocol import MODEL_TERMINALS, FrozenProtocol, content_hash

from ._profile import load_default_contract
from .report import export_results

PolicyFactory = Callable[[api.ResourceScope], api.ClosedLoopPolicy]
BackendFactory = Callable[[api.ResourceScope], api.SimulationBackend]


@dataclass(frozen=True)
class BenchmarkTask:
    """One full task protocol plus local adapters. No code is loaded from JSON."""

    protocol: FrozenProtocol
    rest: RestReferenceBundle
    instruction: str
    action_spec: str
    backend_factory: BackendFactory
    policy_factory: PolicyFactory
    reset_validator: Callable[[api.ResetReceipt], None] | None = None

    @classmethod
    def from_files(
        cls, *, protocol: str | Path, rest: str | Path, **bindings
    ) -> BenchmarkTask:
        """Bind a full single-task protocol and its original reference bundle."""
        frozen = FrozenProtocol.load(Path(protocol))
        reference = rest_reference_from_dict(json.loads(Path(rest).read_text(encoding="utf-8")))
        if reference is None:
            raise ValueError("A complete task rest bundle is required")
        return cls(protocol=frozen, rest=reference, **bindings)


@dataclass(frozen=True)
class _Plan:
    task: str
    orders: dict[int, tuple[str, ...]]
    manifests: dict[str, api.FaultManifest | None]
    protocol_sha256: str
    profile: str
    limits: api.EpisodeLimits
    rest: RestReferenceBundle
    instruction: str
    action_spec: str
    backend_factory: BackendFactory
    policy_factory: PolicyFactory
    reset_validator: Callable[[api.ResetReceipt], None] | None = None
    min_observations: int = 1
    terminals: frozenset[str] = MODEL_TERMINALS

    def metadata(self) -> dict:
        return {
            "seeds": list(self.orders),
            "condition_order_by_seed": self.orders,
            "protocol_sha256": self.protocol_sha256,
            "profile": self.profile,
            "rest_sha256": self.rest.sha256,
            "instruction_sha256": api.canonical_hash(self.instruction),
            "action_spec": self.action_spec,
            "limits": self.limits.to_dict(),
            "manifests": {
                key: None if m is None else {
                    "sha256": m.sha256, "operator_seed": m.operator_seed,
                    "start_index": m.start_index, "stop_index": m.stop_index,
                    "sample_period_s": m.parameters.get("sample_period_s"),
                }
                for key, m in self.manifests.items()
            },
        }


def _frozen_plan(task: BenchmarkTask) -> _Plan:
    doc = task.protocol.document
    baseline = require_baseline_protocol(doc)
    semantics = doc["semantics"]
    (name,) = doc["tasks"]
    if task.rest.sha256 != semantics["rest_reference_sha256"]:
        raise ValueError(f"{name}: rest bundle differs from the task protocol")
    if set(doc["conditions"]) != {"Clean", *FAULTS}:
        raise ValueError(f"{name}: expected Clean and all fourteen faults")
    orders = {
        seed: tuple(semantics["condition_order_by_seed"][str(seed)])
        for seed in doc["seeds"]
    }
    if any(order[0] != "Clean" for order in orders.values()):
        raise ValueError(f"{name}: paired resets require Clean first")
    manifests = {
        label: api.FaultManifest.from_dict(raw) if raw is not None else None
        for label, raw in semantics["manifests"].items()
    }
    if manifests["Clean"] is not None or any(manifests[f] is None for f in FAULTS):
        raise ValueError(f"{name}: invalid assignment of condition manifests")
    return _Plan(
        task=name, orders=orders, manifests=manifests, protocol_sha256=task.protocol.sha256,
        profile=baseline["profile"], limits=api.EpisodeLimits.from_semantics(semantics),
        rest=task.rest,
        instruction=task.instruction, action_spec=task.action_spec,
        backend_factory=task.backend_factory, policy_factory=task.policy_factory,
        reset_validator=task.reset_validator,
        min_observations=doc["acceptance"]["min_observations"],
        terminals=frozenset(doc["acceptance"]["model_terminals"]),
    )


def _status(result: api.EpisodeResult, plan: _Plan) -> tuple[str, str]:
    if not result.cleanup_completed or result.cleanup_errors:
        return "cleanup_error", "resource_close_failed"
    if result.failure and result.failure.code != "delivery_validation_failed":
        return "execution_error", result.failure.code
    if not result.delivery_valid or result.failure:
        report = result.delivery.validation if result.delivery else None
        codes = report.failure_codes if report else ()
        inactive = {
            "INACTIVE_OPERATOR", "NO_CONTACT_SAMPLE", "NO_RELEASE_SAMPLE",
            "NO_LOCAL_UNLOADING_SAMPLE",
        }
        status = "not_triggered" if codes and inactive.issuperset(codes) else "invalid_delivery"
        return status, "|".join(codes) or "delivery_unavailable"
    if result.reset is None or result.observation_count < plan.min_observations:
        return "missing_evidence", "missing_reset_or_observations"
    if not result.inputs or len(result.inputs) != result.query_count:
        return "missing_evidence", "policy_input_receipts"
    if result.outcome not in plan.terminals:
        return "invalid_terminal", result.outcome
    return "ok", ""


def _episode(
    plan: _Plan, seed: int, label: str, reference: str | None, config: dict
) -> tuple[dict, str]:
    task_config = config["tasks"][plan.task]
    fault = plan.manifests[label]
    row = {"task": plan.task, "seed": seed, "condition": label, "model": "",
           "policy_sha256": "", "outcome": "skipped", "status": "skipped", "error": ""}

    def make_policy(scope):
        policy = scope.own(plan.policy_factory(scope))
        identity = policy.identity
        row.update(model=identity.system_id, policy_sha256=identity.sha256)
        if identity.action_spec != plan.action_spec:
            row["error"] = "policy_action_spec_mismatch"
            raise ValueError(row["error"])
        if not config["model"]:
            config["model"] = identity.system_id
        expected = task_config.setdefault("policy", asdict(identity))
        if config["model"] != identity.system_id or expected != asdict(identity):
            row["error"] = "policy_identity_changed"
            raise ValueError(row["error"])
        return policy

    def check_reset(receipt):
        if plan.reset_validator is not None:
            plan.reset_validator(receipt)
        if reference is not None and receipt.simulator_state_sha256 != reference:
            row["error"] = "reset_mismatch"
            raise ValueError(row["error"])

    # The opaque ID carries neither the condition nor the order in which it ran.
    context = api.PolicyEpisodeContext(
        uuid4().hex, plan.task, seed, seed, plan.instruction, plan.action_spec
    )
    result = api.run_episode(
        context=context, limits=plan.limits, backend_factory=plan.backend_factory,
        policy_factory=make_policy, reset_validator=check_reset,
        fault=fault, rest_references=plan.rest if fault else None,
    )
    status, error = _status(result, plan)
    report = result.delivery.validation if result.delivery else None
    row.update(
        episode_id=context.episode_id, outcome=result.outcome, status=status,
        error=row["error"] or error, queries=result.query_count, actions=result.action_count,
        observations=result.observation_count, delivery_valid=result.delivery_valid,
        backend_id=result.backend_id, success_predicate_id=result.success_predicate_id,
        validation_codes="|".join(report.failure_codes) if report else "",
        reset_sha256=result.reset.simulator_state_sha256 if result.reset else "",
        manifest_sha256=fault.sha256 if fault else "",
        affected_records=report.metrics.get("affected_records") if report else None,
        changed_queries=sum(
            item.clean_observation_sha256 != item.delivered_observation_sha256
            for item in result.inputs
        ),
    )
    # Keep exception text with the caller. Export only structured error codes.
    detail = result.failure.message if result.failure else ""
    return row, detail


def _run(plans: list[_Plan], directory: Path, mode: str) -> dict:
    if not plans or len({p.task for p in plans}) != len(plans):
        raise ValueError("Supply one or more distinct tasks")
    config = {
        "mode": mode, "model": "", "package_version": __version__,
        "default_contract_sha256": content_hash(load_default_contract()),
        "tasks": {p.task: p.metadata() for p in plans},
        "formal_acceptance": False,
    }
    directory.mkdir(parents=True, exist_ok=False)
    rows = []
    try:
        for plan in plans:
            for seed, order in plan.orders.items():
                reference = None
                for label in order:
                    if label != "Clean" and reference is None:
                        rows.append(dict(task=plan.task, seed=seed, condition=label,
                                         status="skipped", outcome="skipped", error="clean_unavailable"))
                        continue
                    row, detail = _episode(plan, seed, label, reference, config)
                    rows.append(row)
                    if label == "Clean" and row["status"] == "ok":
                        reference = row["reset_sha256"]
                    if row["status"] in {"execution_error", "cleanup_error"}:
                        # Do not repeat a broken adapter setup across the entire cohort.
                        message = f"{plan.task}/{seed}/{label}: {row['error']}"
                        raise RuntimeError(f"{message} ({detail})" if detail else message)
    finally:
        # Preserve partial evidence on interruption. Incomplete pairs never score.
        summary = export_results(directory, rows, config)
    return summary


def evaluate_all(tasks: Iterable[BenchmarkTask], *, output_dir: str | Path) -> dict:
    """Run each frozen task once in its recorded order and export matched local metrics.

    Each group has a single Clean reset and fourteen independent fault sessions.
    No worker, ledger, job submission, automatic retry or formal acceptance.
    """
    plans = [_frozen_plan(task) for task in tasks]
    return _run(plans, Path(output_dir), "frozen_local")
