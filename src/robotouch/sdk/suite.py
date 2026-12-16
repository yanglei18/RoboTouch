"""In-process, paired evaluation with the frozen task manifests. No scheduler."""

from __future__ import annotations

import json
from collections.abc import Callable, Iterable
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import TYPE_CHECKING
from uuid import uuid4

from robotouch import __version__, api
from robotouch.benchmark import FAULTS
from robotouch.kernel.rest_references import RestReferenceBundle
from robotouch.noise_baseline import require_baseline_protocol
from robotouch.observation_archive import rest_reference_from_dict
from robotouch.protocol import MODEL_TERMINALS, FrozenProtocol, content_hash

from ._profile import load_default_contract
from .checkpoint import FATAL, checkpoint
from .report import export_results

if TYPE_CHECKING:
    from .replay import Recorder

PolicyFactory = Callable[[api.ResourceScope], api.ClosedLoopPolicy]
BackendFactory = Callable[[api.ResourceScope], api.SimulationBackend]
Progress = Callable[[dict], None]


def _read_assets(protocol: str | Path, rest: str | Path) -> tuple[FrozenProtocol, RestReferenceBundle]:
    frozen = FrozenProtocol.load(Path(protocol))
    reference = rest_reference_from_dict(json.loads(Path(rest).read_text(encoding="utf-8")))
    if reference is None:
        raise ValueError("A complete task rest bundle is required")
    return frozen, reference


def _check_inputs(protocol: FrozenProtocol, rest: RestReferenceBundle) -> dict:
    doc = protocol.document
    baseline = require_baseline_protocol(doc)
    if rest.sha256 != doc["semantics"]["rest_reference_sha256"]:
        raise ValueError(f"{doc['tasks'][0]}: rest bundle differs from the task protocol")
    return baseline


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
        frozen, reference = _read_assets(protocol, rest)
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
    baseline = _check_inputs(task.protocol, task.rest)
    semantics = doc["semantics"]
    (name,) = doc["tasks"]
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
    plan: _Plan, seed: int, label: str, reference: str | None, config: dict,
    recorder: Recorder | None = None,
) -> tuple[dict, str]:
    task_config = config["tasks"][plan.task]
    fault = plan.manifests[label]
    row = {"task": plan.task, "seed": seed, "condition": label, "model": "",
           "policy_sha256": "", "outcome": "skipped", "status": "skipped", "error": ""}

    def make_backend(scope):
        backend = scope.own(plan.backend_factory(scope))
        ids = {}
        for field in ("backend_id", "success_predicate_id"):
            value = getattr(backend, field, None)
            ids[field] = value if isinstance(value, str) and value.strip() else None
        if task_config.setdefault("backend", ids) != ids:
            row["error"] = "backend_identity_changed"
            raise ValueError(row["error"])
        return backend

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
        context=context, limits=plan.limits,
        backend_factory=make_backend if "run_id" in config else plan.backend_factory,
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
    if result.reset is not None:
        pairing = result.reset.diagnostics.get("paired_reset")
        if pairing and pairing.get("witnesses"):
            witness = pairing["witnesses"][-1]
            row.update(reset_mode=witness["reset_mode"], reset_exact=witness["exact_match"],
                       snapshot_sha256=witness["snapshot_state_sha256"])
    # Episode scoring and resource cleanup have already finished. Never observe,
    # invoke the policy or advance the fault a second time to make a preview.
    if recorder is not None:
        recorder.capture(row, result)
    # Keep exception text with the caller. Export only structured error codes.
    detail = result.failure.message if result.failure else ""
    return row, detail


def _run(
    plans: list[_Plan], directory: Path, mode: str, *,
    resume: bool = False, progress: Progress | None = None, run_id: str | None = None,
    record: bool = False,
) -> dict:
    if not plans or len({p.task for p in plans}) != len(plans):
        raise ValueError("Supply one or more distinct tasks")
    if type(record) is not bool:
        raise TypeError("record must be a bool")
    recorder = None
    if record:
        if resume or run_id is not None:
            raise ValueError("Recording needs a fresh run without run_id or resume")
        from .replay import Recorder

        recorder = Recorder(directory / "replay")
    config = {
        "mode": mode, "model": "", "package_version": __version__,
        "default_contract_sha256": content_hash(load_default_contract()),
        "tasks": {p.task: p.metadata() for p in plans},
        "formal_acceptance": False,
    }
    schedule = [
        (plan, seed, label) for plan in plans
        for seed, order in plan.orders.items() for label in order
    ]
    rows: list[dict] = []
    with checkpoint(directory, plans, schedule, config, rows, run_id=run_id, resume=resume) as append:
        if recorder is not None:
            recorder.directory.mkdir()
        finalize = append is None
        reference = None
        try:
            for index, (plan, seed, label) in enumerate(schedule):
                if label == "Clean":
                    reference = None
                if index < len(rows):
                    if label == "Clean" and rows[index]["status"] == "ok":
                        reference = rows[index]["reset_sha256"]
                    continue
                if label != "Clean" and reference is None:
                    row = dict(task=plan.task, seed=seed, condition=label,
                               status="skipped", outcome="skipped", error="clean_unavailable")
                    detail = ""
                else:
                    capture = recorder if recorder and seed == next(iter(plan.orders)) else None
                    row, detail = _episode(plan, seed, label, reference, config, capture)
                if append is not None:
                    append(row)
                rows.append(row)
                if label == "Clean" and row["status"] == "ok":
                    reference = row["reset_sha256"]
                if row["status"] in FATAL:
                    finalize = True
                if progress is not None:
                    progress(dict(completed=len(rows), total=len(schedule), task=plan.task,
                                  seed=seed, condition=label, status=row["status"]))
                if row["status"] in FATAL:
                    message = f"{plan.task}/{seed}/{label}: {row['error']}"
                    raise RuntimeError(f"{message} ({detail})" if detail else message)
            finalize = True
        finally:
            if finalize:
                ready = recorder.finish(config) if recorder is not None else False
                summary = export_results(directory, rows, config, allow_progress=append is not None,
                                         recording=record, replay_ready=ready)
    return summary


def evaluate_all(
    tasks: Iterable[BenchmarkTask], *, output_dir: str | Path,
    resume: bool = False, progress: Progress | None = None, run_id: str | None = None,
    record: bool = False,
) -> dict:
    """Run each frozen task once in its recorded order and export matched local metrics.

    Each group has a single Clean reset and fourteen independent fault sessions.
    A stable run_id enables local checkpoints. See docs/guides/resume.md for its scope.
    On a fresh run without checkpoints, record=True saves the first group per task.
    No worker, ledger, job submission, automatic retry or formal acceptance.
    """
    plans = [_frozen_plan(task) for task in tasks]
    return _run(plans, Path(output_dir), "frozen_local",
                resume=resume, progress=progress, run_id=run_id, record=record)
