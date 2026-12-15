"""Offline task-rule replay from recorded facts; no simulator or scoring writes.

The terminal reducer is shared. Task geometry and execution-call coverage are
explicit contracts, not policy/model branches. A matched report is conditional
on recorded control facts and source provenance; it is not physical qualification.
"""

from collections.abc import Callable
from dataclasses import asdict, dataclass
from pathlib import Path

from robotactile.artifacts import Validation, read_json, read_publication
from robotactile.evaluation import validate_condition_receipt
from robotactile.protocol import FrozenProtocol, content_hash
from robotactile.results import ExecutionBinding
from robotactile.task_evidence import (
    LIFT_BOTTLE_PREDICATE_ID,
    TaskCheckContext,
    lift_bottle_early_stop,
    recompute_lift_bottle_checks,
)

_PHYSICS_STEPS = {
    "robotactile_fixed_endpoint_v1": 2,
    "robotactile_n0_training_60hz_ee_v1": 2,
    "robotactile_n0_retrained_10hz_ee_v1": 12,
}


@dataclass(frozen=True)
class LiftBottleOutcomeContract:
    """Supply from the frozen plan, never derive limits from worker diagnostics.

    The supported official predicate and fixed-cadence executors are pinned in
    this implementation. Stock variable-step actions need their own coverage
    binding and cannot silently use the fixed two-check rule.
    """

    action_execution_contract: str
    action_horizon: int
    early_stop_capable: bool
    max_actions: int
    max_queries: int
    decimation: int = 1

    def __post_init__(self) -> None:
        if (
            type(self.action_execution_contract) is not str
            or self.action_execution_contract not in _PHYSICS_STEPS
        ):
            raise ValueError("unsupported fixed-cadence execution contract")
        for name in ("action_horizon", "max_actions", "max_queries", "decimation"):
            if type(getattr(self, name)) is not int or getattr(self, name) < 1:
                raise ValueError(f"{name} must be a positive integer")
        if type(self.early_stop_capable) is not bool:
            raise ValueError("early_stop_capable must be bool")
        if self.physics_steps % self.decimation:
            raise ValueError("fixed cadence must have integral native steps")

    @property
    def physics_steps(self) -> int:
        return _PHYSICS_STEPS[self.action_execution_contract]


def resolve_terminal(
    *,
    success: bool,
    execution_success: bool,
    plan_success: bool,
    early_stop: bool,
    horizon_reached: bool,
) -> str:
    """Success > execution/plan failure > early stop > horizon > running."""
    if any(
        type(value) is not bool
        for value in (
            success,
            execution_success,
            plan_success,
            early_stop,
            horizon_reached,
        )
    ):
        raise ValueError("terminal facts must be bool")
    if success:
        return "success"
    if not execution_success or not plan_success:
        return "task_failure"
    if early_stop:
        return "early_stop"
    return "timeout" if horizon_reached else "running"


def recompute_lift_bottle_outcome(
    document: dict, contract: LiftBottleOutcomeContract
) -> dict:
    """Recompute latch, early stop and terminal precedence without native booleans.

    Missing/unsupported evidence is unverifiable, not a fabricated failure. The
    caller separately validates publication/source hashes. Neither this function
    nor a matching report changes a publication, eligibility or a frozen plan.
    """
    if type(contract) is not LiftBottleOutcomeContract:
        raise TypeError("an explicit frozen outcome contract is required")
    report = {
        "schema": "robotactile.task-outcome-recomputation.v1",
        "scope": "recorded_fixed_cadence_task_and_control_facts",
        "success_predicate_id": LIFT_BOTTLE_PREDICATE_ID,
        "contract": asdict(contract),
        "status": "unverifiable",
        "recomputed_outcome": None,
        "declared_outcome": document.get("episode", {}).get("outcome"),
        "declared_outcome_match": None,
        "coverage_complete": False,
        "budget_verified": False,
        "failure_facts_verified": False,
        "returned_execution_facts_verified": False,
        "execution_call_facts": None,
        "source_coverage_verified": False,
        "scientific_outcome_rejudged": False,
        "formal_results_added": 0,
        "execution_diagnostics": explain_lift_bottle_execution(document, contract),
    }
    try:
        facts = _replay(document, contract)
    except (ValueError, KeyError, TypeError) as exc:
        return {**report, "reasons": [str(exc)]}
    return {**report, **facts}


def _native_call_groups(document: dict, contract: LiftBottleOutcomeContract) -> dict:
    """Parse the shared call tree once per consumer; no terminal interpretation."""
    context, episode = document["context"], document["episode"]
    evidence = episode.get("native_call_evidence")
    if (
        context["task"] != "lift_bottle"
        or document["limits"]
        != {
            "max_actions": contract.max_actions,
            "max_queries": contract.max_queries,
        }
        or not isinstance(evidence, dict)
        or evidence.get("schema") != "robotactile.native-call-evidence.v1"
        or evidence.get("scope") != "observed_backend_and_nested_calls"
        or not isinstance(evidence.get("events"), list)
    ):
        raise ValueError("invalid native-call evidence or frozen task/limits")
    groups = {}
    previous = -1
    for event in evidence["events"]:
        ctx = TaskCheckContext(**event["context"])
        query = ctx.query_index
        group = -1 if ctx.phase == "reset" else query
        if (
            ctx.episode_id != context["episode_id"]
            or (ctx.phase == "reset" and (query is not None or ctx.action_offset != 0))
            or (
                ctx.phase == "execute"
                and (
                    type(query) is not int
                    or not 0 <= query < episode["query_count"]
                    or ctx.action_offset
                    != episode["inputs"][query]["observation_index"]
                )
            )
        ):
            raise ValueError("native-call episode/query/action binding mismatch")
        calls = groups.setdefault(group, [])
        index, parent = event["call_index"], event["parent_call_index"]
        if (
            group < previous
            or type(index) is not int
            or index != len(calls)
            or (index == 0 and parent is not None)
            or (index > 0 and (type(parent) is not int or not 0 <= parent < index))
        ):
            raise ValueError("native-call order or parent mismatch")
        operation = event["operation_id"]
        if index == 0 and operation != f"robotactile.backend.{ctx.phase}.v1":
            raise ValueError("native-call root is not the bound backend call")
        if event["capture_error"] is not None or event["call_status"] not in {
            "completed",
            "failed",
        }:
            raise ValueError("incomplete native-call capture")
        if not all(isinstance(event[key], dict) for key in ("before", "after")):
            raise ValueError("missing native-call before/after observation")
        if event["call_status"] == "failed":
            if not isinstance(event["exception"], dict) or event["result"] is not None:
                raise ValueError("missing native exception facts")
        elif event["exception"] is not None or not isinstance(event["result"], dict):
            raise ValueError("missing native return facts")
        calls.append(event)
        previous = group
    return groups


def explain_lift_bottle_execution(
    document: dict, contract: LiftBottleOutcomeContract
) -> dict:
    """Explain recorded native failure facts, never convert a crash to a score.

    Planner status is its raw API return, not an independent rerun of the solver.
    The fixed-cadence rejection path increments the native action count but does
    not advance physics; the existing backend can then raise continuity failure.
    """
    report = {
        "status": "unavailable",
        "planner_calls": [],
        "backend_exceptions": [],
        "physical_failure_rejudged": False,
    }
    try:
        if document["episode"].get("native_call_evidence") is None:
            return report
        groups = _native_call_groups(document, contract)
        planners, errors = [], []
        for group, calls in groups.items():
            root = calls[0]
            if root["call_status"] == "failed":
                errors.append(
                    {
                        "query_index": root["context"]["query_index"],
                        "operation_id": root["operation_id"],
                        **root["exception"],
                    }
                )
            for event in calls:
                if event["operation_id"] != "univtac.plan_arm.v1":
                    continue
                parent = event["parent_call_index"]
                action = None
                states = [event["before"], event["after"]]
                if group == -1:
                    # Reset may plan directly, without a benchmark action. Do
                    # not invent a take_action parent or execution-failure fact.
                    if parent != 0:
                        raise ValueError("reset planner is not bound to backend.reset")
                else:
                    if (
                        parent is None
                        or calls[parent]["operation_id"] != "univtac.take_action.v1"
                    ):
                        raise ValueError("planner call is not bound to take_action")
                    action = calls[parent]
                    if action["parent_call_index"] != 0:
                        raise ValueError("action call is not bound to backend.execute")
                    states.extend((action["before"], action["after"]))
                for state in states:
                    if state.get(
                        "action_execution_contract"
                    ) != contract.action_execution_contract or any(
                        type(state.get(k)) is not int or state[k] < 0
                        for k in ("native_action_count", "native_step_id")
                    ):
                        raise ValueError(
                            "native counters or cadence do not match contract"
                        )
                result = event["result"]
                classification = (
                    "planner_exception"
                    if event["call_status"] == "failed"
                    else "planner_accepted"
                )
                if result is not None:
                    if (
                        type(result.get("is_mapping")) is not bool
                        or type(result.get("status_present")) is not bool
                    ):
                        raise ValueError("missing raw planner return kind")
                    rejected = (
                        not result["is_mapping"]
                        or not result["status_present"]
                        or result.get("status") != "Success"
                    )
                    if rejected and action is None:
                        classification = "planner_rejected_during_reset"
                    elif rejected:
                        before, after = action["before"], action["after"]
                        returned = action["result"]
                        if (
                            action["call_status"] != "completed"
                            or returned is None
                            or returned.get("execution_return") is not False
                            or type(returned.get("success_return")) is not bool
                            or after["native_action_count"]
                            != before["native_action_count"] + 1
                            or after["native_step_id"] != before["native_step_id"]
                            or any(
                                state["native_step_id"] != before["native_step_id"]
                                or state["native_action_count"]
                                != after["native_action_count"]
                                for state in (event["before"], event["after"])
                            )
                        ):
                            raise ValueError(
                                "planner rejection contradicts original no-step action return"
                            )
                        classification = "planner_rejected_no_step"
                planners.append(
                    {
                        "phase": "reset" if group == -1 else "execute",
                        "query_index": None if group == -1 else group,
                        "call_index": event["call_index"],
                        "classification": classification,
                        "raw_result": result,
                        "exception": event["exception"],
                    }
                )
        return {
            **report,
            "status": "recorded_calls_consistent",
            "planner_calls": planners,
            "backend_exceptions": errors,
        }
    except (ValueError, KeyError, TypeError, IndexError) as exc:
        return {**report, "status": "unverifiable", "reason": str(exc)}


def read_lift_bottle_outcome(
    protocol: FrozenProtocol,
    binding: ExecutionBinding,
    publication: Path,
    *,
    validator: Callable[[FrozenProtocol, ExecutionBinding, Path], Validation],
    validator_sha256: str,
    condition: str = "Clean",
    max_files: int = 10000,
    max_bytes: int = 1073741824,
) -> dict:
    """Replay a verified package using the caller's original frozen plan.

    The validator is trusted caller code, never selected by the package. Source
    hashes bind the recorded execution to the supplied plan; they do not prove
    actual executed code, physical state or missing failure facts. No acceptance
    or evidence tier changes, including for an engineering publication.
    """
    if binding.key.task != "lift_bottle":
        raise ValueError("the pinned outcome rule only supports lift_bottle")
    if (
        condition not in protocol.document["conditions"]
        or condition in {".", ".."}
        or "/" in condition
        or "\\" in condition
    ):
        raise ValueError("expected a declared condition with a plain file name")
    rule = protocol.document["conditions"][condition]
    if binding.key.model in rule["unsupported_models"]:
        raise ValueError("unsupported conditions have no task outcome to replay")
    contract = LiftBottleOutcomeContract(
        **protocol.document["semantics"]["outcome_contract"]
    )
    if not callable(validator):
        raise ValueError("explicit callable validator required")
    replay = None

    def validate_and_replay(
        frozen: FrozenProtocol, bound: ExecutionBinding, payload: Path
    ) -> Validation:
        nonlocal replay
        validation = validator(frozen, bound, payload)
        document = read_json(
            payload / "output" / f"{condition}.json", max_bytes=max_bytes
        )
        result = validate_condition_receipt(frozen, bound, condition, document)
        if result not in validation.results:
            raise ValueError("condition receipt differs from published validation")
        replay = recompute_lift_bottle_outcome(document, contract)
        return validation

    # Read/replay inside the existing pre/post hash validation window, not from
    # a second unchecked read after the immutable package has been verified.
    published = read_publication(
        publication,
        protocol,
        binding,
        validator=validate_and_replay,
        validator_sha256=validator_sha256,
        max_files=max_files,
        max_bytes=max_bytes,
    )
    assert replay is not None  # read_publication always invokes its validator.
    return {
        "schema": "robotactile.published-task-outcome.v1",
        "status": replay["status"],
        "evidence_tier": published.evidence_tier,
        "condition": condition,
        "protocol_sha256": protocol.sha256,
        "binding_sha256": binding.sha256,
        "binding": asdict(binding),
        "package_sha256": published.package_sha256,
        "validator_sha256": validator_sha256,
        "outcome_contract_sha256": content_hash(asdict(contract)),
        "publication_revalidated": True,
        "publication_failure": asdict(published.failure) if published.failure else None,
        "source_identity_bound_to_plan": True,
        "cleanup_is_recorded_not_live_probe": True,
        "task_outcome": replay,
        "scientific_outcome_rejudged": False,
        "formal_results_added": 0,
    }


def _execution_call_facts(
    document: dict, contract: LiftBottleOutcomeContract
) -> list[dict] | None:
    """Bind raw action/planner returns to every committed action.

    This verifies recorded API facts, not source coverage or physical validity.
    Old receipts with no nested calls stay readable but cannot pass the opt-in
    task gate. A partial/contradictory nested trace is never silently ignored.
    """
    episode = document["episode"]
    evidence = episode.get("native_call_evidence")
    if evidence is None:
        return None
    groups = _native_call_groups(document, contract)
    if not any(len(calls) > 1 for group, calls in groups.items() if group != -1):
        return None
    if set(groups) != {-1, *range(episode["query_count"])}:
        raise ValueError("native calls do not cover reset and every execution query")
    reset = groups[-1][0]
    if (
        reset["call_status"] != "completed"
        or reset["result"].get("native_reset_id")
        != document["reset"]["native_reset_id"]
    ):
        raise ValueError("native reset call differs from the recorded reset")
    previous_step = document["reset"]["diagnostics"]["native_step_id"]
    rows = []

    def counter(state, action, step):
        if (
            state.get("action_execution_contract") != contract.action_execution_contract
            or type(state.get("native_action_count")) is not int
            or state["native_action_count"] != action
            or type(state.get("native_step_id")) is not int
            or state["native_step_id"] != step
        ):
            raise ValueError(
                "native action/planner counters differ from returned transitions"
            )

    for query, batch in enumerate(episode["backend_evidence"]["executions"]):
        calls = groups[query]
        transitions = batch["transitions"]
        root = calls[0]
        requested = batch["requested_action_count"]
        committed = episode["commits"][query]["executed_actions"]
        if (
            root["call_status"] != "completed"
            or type(root["before"].get("requested_action_count")) is not int
            or root["before"].get("requested_action_count") != requested
            or type(root["after"].get("requested_action_count")) is not int
            or root["after"].get("requested_action_count") != requested
            or type(root["result"].get("executed_action_count")) is not int
            or root["result"]["executed_action_count"] != len(transitions)
            or len(committed) != len(transitions)
            or len(calls) != 1 + 2 * len(transitions)
        ):
            raise ValueError(
                "native call tree does not cover the returned batch exactly"
            )
        for index, (transition, action) in enumerate(
            zip(transitions, committed, strict=True)
        ):
            take, plan = calls[1 + 2 * index : 3 + 2 * index]
            number, step = len(rows) + 1, transition["native_step_id"]
            if (
                take["operation_id"] != "univtac.take_action.v1"
                or take["parent_call_index"] != 0
                or plan["operation_id"] != "univtac.plan_arm.v1"
                or plan["parent_call_index"] != take["call_index"]
                or take["call_status"] != "completed"
                or plan["call_status"] != "completed"
            ):
                raise ValueError(
                    "expected one completed take_action/planner pair per transition"
                )
            counter(take["before"], number - 1, previous_step)
            counter(take["after"], number, step)
            for state in (plan["before"], plan["after"]):
                counter(state, number, previous_step)
            if step - previous_step != contract.physics_steps // contract.decimation:
                raise ValueError("native action did not advance the frozen cadence")
            # Scalar values are captured from the very object sent to take_action,
            # including the index-only EE8 wrapper. No dtype conversion or tolerance
            # is introduced when matching the immutable committed actions.
            for state in (take["before"], take["after"]):
                value = state.get("action")
                if (
                    not isinstance(value, list)
                    or len(value) != 8
                    or any(type(v) not in (int, float) for v in value)
                    or value != action
                ):
                    raise ValueError("native action differs from the committed action")
            result, planned = take["result"], plan["result"]
            if (
                type(result.get("execution_return")) is not bool
                or type(result.get("success_return")) is not bool
                or planned.get("is_mapping") is not True
                or planned.get("status_present") is not True
                or planned.get("status") != "Success"
                or result["execution_return"] is not True
            ):
                # A rejected fixed-cadence plan cannot produce an advancing
                # transition. An exception/no-step return stays a crash/gap.
                raise ValueError(
                    "native returned-action facts cannot justify an advancing transition"
                )
            rows.append(
                {
                    "query_index": query,
                    "action": number,
                    "native_step_id": step,
                    "take_action_call_index": take["call_index"],
                    "planner_call_index": plan["call_index"],
                    "execution_success": result["execution_return"],
                    "plan_success": planned["status"] == "Success",
                    "returned_success": result["success_return"],
                }
            )
            previous_step = step
    return rows


def _replay(document: dict, contract: LiftBottleOutcomeContract) -> dict:
    checked = recompute_lift_bottle_checks(document)
    episode = document["episode"]
    if document["limits"] != {
        "max_actions": contract.max_actions,
        "max_queries": contract.max_queries,
    }:
        raise ValueError("engine budgets differ from the frozen outcome contract")
    backend = episode.get("backend_evidence")
    if not backend or backend["success_predicate_id"] != LIFT_BOTTLE_PREDICATE_ID:
        raise ValueError("missing pinned backend execution evidence")
    execution_calls = _execution_call_facts(document, contract)
    events = episode["task_check_evidence"]["events"]
    groups: dict[int | None, list[tuple[dict, dict]]] = {}
    for event, geometry in zip(events, checked["checks"], strict=True):
        groups.setdefault(event["context"]["query_index"], []).append((event, geometry))
    reset_checks = groups.get(None, [])
    if len(reset_checks) != 1:
        raise ValueError("fixed-cadence reset requires one bound endpoint check")
    reset = document["reset"]["diagnostics"]
    _cadence(reset, contract)
    if (
        type(reset.get("decimation")) is not int
        or reset["decimation"] != contract.decimation
    ):
        raise ValueError("reset decimation differs from the frozen contract")
    event, geometry = reset_checks[0]
    initial = event["state"]
    if (
        initial["native_step_id"] != reset["native_step_id"]
        or initial["native_action_count"] != 0
        or initial["native_success_latched"] is not False
    ):
        raise ValueError(
            "reset endpoint/count/latch is not the supported initial state"
        )
    ever_success = geometry["geometric_success"]
    native_latch = False  # Backend reset checks do not update task.eval_success.
    mismatches = []

    def compare(name: str, recorded: object, expected: object) -> None:
        if type(recorded) is not type(expected) or recorded != expected:
            mismatches.append(
                {"field": name, "recorded": recorded, "expected": expected}
            )

    compare(
        "reset.official_success_check",
        reset.get("official_success_check"),
        ever_success,
    )
    compare("reset.success_check", reset.get("success_check"), ever_success)
    compare("reset.early_stop", reset.get("early_stop"), False)
    previous_step = reset["native_step_id"]
    action_count = 0
    rows = []
    outcome = "running"
    for query, batch in enumerate(backend["executions"]):
        samples = groups.get(query, [])
        transitions = batch["transitions"]
        if len(samples) != 2 * len(transitions):
            raise ValueError("fixed cadence needs two endpoint checks per action")
        for index, transition in enumerate(transitions):
            action_count += 1
            if outcome != "running":
                mismatches.append(
                    {
                        "field": "action_after_recomputed_terminal",
                        "action": action_count,
                    }
                )
            if native_latch:
                raise ValueError(
                    "fixed-cadence native latch should prevent another advancing action"
                )
            diag = transition["diagnostics"]
            _cadence(diag, contract)
            if (
                type(diag.get("action_horizon")) is not int
                or diag["action_horizon"] != contract.action_horizon
            ):
                raise ValueError("native action horizon differs from frozen contract")
            step = transition["native_step_id"]
            if step - previous_step != contract.physics_steps // contract.decimation:
                raise ValueError("native steps differ from frozen fixed cadence")
            pair = samples[2 * index : 2 * index + 2]
            first, second = pair[0][0]["state"], pair[1][0]["state"]
            for state in (first, second):
                if (
                    state["native_step_id"] != step
                    or state["native_action_count"] != action_count
                ):
                    raise ValueError(
                        "predicate call is not bound to its action endpoint"
                    )
            if any(
                first[name] != second[name] for name in ("bottle_pose", "target_pose")
            ):
                raise ValueError(
                    "fixed-cadence endpoint poses changed between predicate calls"
                )
            endpoint_success = pair[0][1]["geometric_success"]
            compare(
                f"action[{action_count}].pre_latch",
                first["native_success_latched"],
                native_latch,
            )
            native_latch = native_latch or endpoint_success
            compare(
                f"action[{action_count}].post_latch",
                second["native_success_latched"],
                native_latch,
            )
            ever_success = (
                ever_success or native_latch or pair[1][1]["geometric_success"]
            )
            early_stop = contract.early_stop_capable and lift_bottle_early_stop(
                second["bottle_pose"], second["target_pose"], action_count
            )
            # A non-advancing planner failure never returns this fixed-cadence
            # transition. Its diagnostics cannot prove a physical failure here.
            plan = diag.get("n0_fixed_cadence")
            if (
                diag.get("execution_success") is not True
                or diag.get("plan_success") is not True
                or not isinstance(plan, dict)
                or plan.get("status") != "Success"
            ):
                raise ValueError(
                    "execution/plan failure lacks independent returned-action facts"
                )
            call = (
                execution_calls[action_count - 1]
                if execution_calls is not None
                else None
            )
            if call is not None:
                compare(
                    f"action[{action_count}].action_returned_success",
                    call["returned_success"],
                    native_latch,
                )
                compare(
                    f"action[{action_count}].execution_success",
                    diag.get("execution_success"),
                    call["execution_success"],
                )
                compare(
                    f"action[{action_count}].plan_success",
                    diag.get("plan_success"),
                    call["plan_success"],
                )
            for name, expected in (
                ("returned_success", native_latch),
                ("official_success_check", endpoint_success),
                ("official_transition_success", native_latch or endpoint_success),
                ("official_ever_success", ever_success),
                ("success_check", ever_success),
                ("early_stop", early_stop),
            ):
                compare(f"action[{action_count}].{name}", diag.get(name), expected)
            outcome = resolve_terminal(
                success=ever_success,
                execution_success=call["execution_success"] if call else True,
                plan_success=call["plan_success"] if call else True,
                early_stop=early_stop,
                horizon_reached=action_count >= contract.action_horizon,
            )
            compare(
                f"action[{action_count}].native_signal", transition["signal"], outcome
            )
            rows.append(
                {
                    "action": action_count,
                    "native_step_id": step,
                    "success_latched": ever_success,
                    "early_stop": early_stop,
                    "recomputed_native_signal": outcome,
                }
            )
            previous_step = step
        if outcome == "running" and (
            action_count >= contract.max_actions or query + 1 >= contract.max_queries
        ):
            outcome = "timeout"
        compare(
            f"query[{query}].commit",
            episode["commits"][query]["terminal_signal"],
            outcome,
        )
    compare("outcome", episode["outcome"], outcome)
    return {
        "status": "mismatch"
        if mismatches or checked["status"] != "matched"
        else "matched",
        "recomputed_outcome": outcome,
        "declared_outcome_match": outcome == episode["outcome"],
        "coverage_complete": True,
        "budget_verified": True,
        "native_predicate_returns_match": checked["status"] == "matched",
        "returned_execution_facts_verified": execution_calls is not None,
        "execution_call_facts": execution_calls,
        "actions_recomputed": len(rows),
        "actions": rows,
        "mismatches": [*checked["native_return_mismatches"], *mismatches],
        "reasons": [],
    }


def _cadence(diagnostics: dict, contract: LiftBottleOutcomeContract) -> None:
    if (
        diagnostics.get("action_execution_contract")
        != contract.action_execution_contract
        or type(diagnostics.get("physics_steps_per_action")) is not int
        or diagnostics["physics_steps_per_action"] != contract.physics_steps
        or diagnostics.get("native_step_contract")
        != "fixed_physics_steps_per_action_v1"
    ):
        raise ValueError("recorded execution cadence differs from frozen contract")
