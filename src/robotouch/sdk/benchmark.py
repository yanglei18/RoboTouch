"""One entry point for local runs. Standard and custom plans stay separate."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import replace
from pathlib import Path
from typing import Any
from uuid import uuid4

from robotouch import api
from robotouch.benchmark import FAULTS
from robotouch.kernel.rest_references import RestReferenceBundle
from robotouch.model_support.action_specs import validate_action_spec

from ._profile import load_default_contract, preview_manifest
from .report import Results
from .suite import (
    BackendFactory,
    BenchmarkTask,
    PolicyFactory,
    Progress,
    _check_inputs,
    _frozen_plan,
    _Plan,
    _read_assets,
    _run,
)


def _bindings(model, env, instruction, action_spec):
    if not callable(model) or not callable(env):
        raise TypeError("model and env must be episode factories accepting a ResourceScope")
    if not isinstance(instruction, str) or not instruction.strip():
        raise ValueError("Supply the task instruction used by your policy")
    specs = {x for x in (action_spec, getattr(env, "action_spec", None),
                         getattr(model, "action_spec", None)) if x is not None}
    if len(specs) != 1:
        raise ValueError("Supply a single action_spec shared by model and env")
    return validate_action_spec(specs.pop())


def _task_name(task: str) -> str:
    if not isinstance(task, str) or not task.strip() or task in {".", ".."} or Path(task).name != task:
        raise ValueError("Expected a task name, not a directory")
    return task


def _assets(task: str, assets: str | Path | None) -> dict[str, Path]:
    root = Path(assets) if assets is not None else Path("assets") / _task_name(task)
    paths = {"protocol": root / "protocol.json", "rest": root / "rest-reference.json"}
    missing = [str(p) for p in paths.values() if not p.is_file()]
    if missing:
        raise FileNotFoundError(
            "Missing task assets: " + ", ".join(missing)
            + ". Supply the complete protocol and original rest bundle. See docs/external-assets.md."
        )
    return paths


def inspect_assets(task: str, assets: str | Path | None = None) -> dict:
    """Read just the two frozen task inputs. Never import an adapter or start a simulator."""
    paths = _assets(_task_name(task), assets)
    protocol, reference = _read_assets(**paths)
    baseline = _check_inputs(protocol, reference)
    doc = protocol.document
    if doc["tasks"] != [task]:
        raise ValueError(f"Requested {task}, but the supplied protocol defines {doc['tasks']}")
    return {
        "task": task, "profile": baseline["profile"], "seeds": len(doc["seeds"]),
        "conditions": len(doc["conditions"]), "protocol_sha256": protocol.sha256,
        "rest_sha256": reference.sha256,
    }


class Benchmark:
    """Build a validated local plan. No policy or simulator is created until evaluate()."""

    def __init__(
        self, *, task: str, model: PolicyFactory, env: BackendFactory,
        instruction: str, assets: str | Path | None = None, action_spec: str | None = None,
        reset_validator=None,
    ):
        name = _task_name(task)
        spec = _bindings(model, env, instruction, action_spec)
        binding = BenchmarkTask.from_files(
            **_assets(name, assets), instruction=instruction, action_spec=spec,
            backend_factory=env, policy_factory=model, reset_validator=reset_validator,
        )
        plan = _frozen_plan(binding)
        if plan.task != name:
            raise ValueError(f"Requested {name}, but the supplied protocol defines {plan.task}")
        self._plans = [plan]
        self._mode = "frozen_local"

    @classmethod
    def _build(cls, plans: list[_Plan], mode: str) -> Benchmark:
        if not plans or len({p.task for p in plans}) != len(plans):
            raise ValueError("Expected at least one task and no duplicate task names")
        obj = cls.__new__(cls)
        obj._plans, obj._mode = plans, mode
        return obj

    @classmethod
    def from_tasks(cls, tasks: Iterable[BenchmarkTask]) -> Benchmark:
        """Use the same task factories as evaluate_all()."""
        return cls._build([_frozen_plan(task) for task in tasks], "frozen_local")

    @classmethod
    def demo(cls, *, model: PolicyFactory | None = None) -> Benchmark:
        """Use the CPU contact example with its own synthetic references."""
        from .demo import _demo_plan

        return cls._build([_demo_plan(model)], "synthetic")

    @classmethod
    def custom(
        cls, *, task: str, model: PolicyFactory, env: BackendFactory, instruction: str,
        seeds: Iterable[int], fps: int, max_actions: int, rest: RestReferenceBundle,
        spatial_calibration: Mapping[str, Any], operator_seed: int,
        action_spec: str | None = None, reset_validator=None,
    ) -> Benchmark:
        """Use the packaged operators on a new local task with one observation per action."""
        name = _task_name(task)
        spec = _bindings(model, env, instruction, action_spec)
        cohort = tuple(seeds)
        if not cohort or any(type(s) is not int or s < 0 for s in cohort) or len(set(cohort)) != len(cohort):
            raise ValueError("Custom seeds must be distinct nonnegative integers")
        if type(operator_seed) is not int or operator_seed < 0:
            raise ValueError("operator_seed must be a nonnegative integer")
        if type(fps) is not int or fps not in (60, 120):
            raise ValueError("Expected a tactile clock of 60 or 120 Hz")
        limits = api.EpisodeLimits(max_actions=max_actions, max_queries=max_actions)
        if fps == 120 and max_actions % 2:
            raise ValueError("120 Hz requires an even number of actions")
        if not isinstance(rest, RestReferenceBundle) or not isinstance(spatial_calibration, Mapping):
            raise TypeError("Custom tasks require both rest references and spatial calibration")
        order = ("Clean", *FAULTS)
        contract = load_default_contract()
        manifests = {
            label: preview_manifest(label.removesuffix("-s5"), fps, operator_seed,
                                    max_actions, rest, spatial_calibration, _contract=contract)
            for label in order
        }
        digest = api.canonical_hash({
            "mode": "custom", "task": name, "seeds": list(cohort), "order": list(order),
            "limits": limits.to_dict(), "rest": rest.sha256, "action_spec": spec,
            "manifests": [m.sha256 if m else None for m in manifests.values()],
        })
        plan = _Plan(
            task=name, orders={seed: order for seed in cohort}, manifests=manifests,
            protocol_sha256=digest, profile="custom", limits=limits, rest=rest,
            instruction=instruction, action_spec=spec, policy_factory=model,
            backend_factory=env, reset_validator=reset_validator,
        )
        return cls._build([plan], "custom")

    @property
    def mode(self) -> str:
        return self._mode

    @property
    def task_profiles(self) -> dict[str, str]:
        """Return a copy of the validated profile name for each task."""
        return {plan.task: plan.profile for plan in self._plans}

    @property
    def episodes(self) -> int:
        return sum(len(order) for plan in self._plans for order in plan.orders.values())

    def first_group(self) -> Benchmark:
        """Select the first complete seed after validating the full task protocol."""
        if self.mode != "frozen_local" or len(self._plans) != 1:
            raise ValueError("A first-group check needs a single frozen task")
        plan, = self._plans
        seed = next(iter(plan.orders))
        return self._build([replace(plan, orders={seed: plan.orders[seed]})], self.mode)

    def evaluate(
        self, *, output_dir: str | Path | None = None, progress: Progress | None = None,
        run_id: str | None = None, resume: bool = False, record: bool = False,
    ) -> Results:
        """Run once. Optionally record the first seed of each task on a fresh run."""
        if output_dir is None and (run_id is not None or resume):
            raise ValueError("Specify output_dir for a resumable run")
        directory = Path(output_dir) if output_dir is not None else Path("robotouch-output") / uuid4().hex
        _run(self._plans, directory, self.mode, progress=progress, run_id=run_id,
             resume=resume, record=record)
        return Results(directory.resolve())
