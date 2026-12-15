"""CPU corroboration of recorded lift-bottle poses, not physical success scoring.

Convention v1: poses map local coordinates to world coordinates; quaternions
are scalar-first wxyz. Relative pose is inverse(target) @ bottle, matching
UniVTAC Pose.rebase(target). Nonzero quaternions are normalized before rotation.
Only recorded states are inspected: unrecorded substep success may be latched.
"""

import json
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager, suppress
from contextvars import ContextVar
from dataclasses import dataclass, field, replace
from numbers import Real
from typing import TypeVar

import numpy as np

GEOMETRY_VERSION = "lift-bottle-recorded-geometry-v1"
DIAGNOSTIC_SCHEMA = "univtac-lift-bottle-predicate-v1"
LIFT_BOTTLE_PREDICATE_ID = "univtac-upstream-05bcd3ed.lift_bottle.check_success.v1"
_TERMINALS = {"success", "task_failure", "timeout", "early_stop"}


@dataclass(frozen=True)
class TaskCheckContext:
    episode_id: str
    phase: str
    query_index: int | None
    action_offset: int

    def __post_init__(self) -> None:
        if not isinstance(self.episode_id, str) or not self.episode_id:
            raise ValueError("task-check episode_id must be nonempty")
        if self.phase not in ("reset", "execute"):
            raise ValueError("task-check phase must be reset or execute")
        indices = [self.action_offset]
        if self.query_index is not None:
            indices.append(self.query_index)
        for value in indices:
            if type(value) is not int or value < 0:
                raise ValueError("task-check indices must be nonnegative integers")


@dataclass(frozen=True)
class TaskCheck:
    context: TaskCheckContext
    call_index: int
    predicate_id: str
    state: dict | None
    native_result: bool | None
    capture_error: str | None
    call_status: str = "entered"


@dataclass(frozen=True)
class NativeCall:
    """Passive call facts, not a replacement for a backend terminal decision."""

    context: TaskCheckContext
    call_index: int
    parent_call_index: int | None
    operation_id: str
    before: dict | None = None
    after: dict | None = None
    result: dict | None = None
    exception: dict | None = None
    capture_error: str | None = None
    call_status: str = "entered"


@dataclass
class _TaskCheckScope:
    context: TaskCheckContext
    events: list[TaskCheck]
    open: bool = True
    calls: list[NativeCall] = field(default_factory=list)
    parent_call_index: int | None = None


_TASK_CHECK_SCOPE: ContextVar[_TaskCheckScope | None] = ContextVar(
    "robotactile_task_check_scope", default=None
)
_T = TypeVar("_T")


@contextmanager
def backend_evidence_scope(context: TaskCheckContext) -> Iterator[_TaskCheckScope]:
    """One context for predicate checks and nested native execution calls."""
    if type(context) is not TaskCheckContext:
        raise TypeError("typed task-check context required")
    state = _TaskCheckScope(context, [])
    token = _TASK_CHECK_SCOPE.set(state)
    try:
        yield state
    finally:
        state.open = False
        _TASK_CHECK_SCOPE.reset(token)


@contextmanager
def task_check_scope(context: TaskCheckContext) -> Iterator[list[TaskCheck]]:
    """Preserve the check-only API while sharing the backend capture context."""
    with backend_evidence_scope(context) as state:
        yield state.events


def _require_json_state(value: object) -> None:
    if type(value) is dict:
        for key, item in value.items():
            if type(key) is not str:
                raise TypeError("task state keys must be strings")
            _require_json_state(item)
    elif type(value) is list:
        for item in value:
            _require_json_state(item)
    elif value is not None and type(value) not in (bool, int, float, str):
        raise TypeError("task state must contain only JSON values")


def _error_text(exc: BaseException) -> str:
    try:
        return f"{type(exc).__name__}: {exc}"
    except BaseException:
        return f"{type(exc).__name__}: <unprintable exception>"


def capture_native_call(
    operation_id: str,
    snapshot: Callable[[], dict],
    call: Callable[[], _T],
    project_result: Callable[[_T], dict],
) -> _T:
    """Observe one existing call, preserving its return/exception identity.

    Snapshot/projection errors are evidence gaps, never backend failures. Native
    cancellation is recorded and re-raised without invoking more observers.
    No active scope means zero snapshot/projection work.
    """
    active = _TASK_CHECK_SCOPE.get()
    if active is None or not active.open:
        return call()
    index, parent = len(active.calls), active.parent_call_index
    active.calls.append(NativeCall(active.context, index, parent, operation_id))

    def record(name: str, observe: Callable[[], dict]) -> None:
        try:
            value = observe()
            if not isinstance(operation_id, str) or not operation_id:
                raise ValueError("native operation_id must be nonempty")
            if type(value) is not dict:
                raise TypeError("native call observation must be a JSON object")
            _require_json_state(value)
            value = json.loads(json.dumps(value, allow_nan=False))
            active.calls[index] = replace(active.calls[index], **{name: value})
        except Exception as exc:
            error = "; ".join(
                filter(
                    None,
                    (
                        active.calls[index].capture_error,
                        f"{name}: {_error_text(exc)}",
                    ),
                )
            )
            active.calls[index] = replace(active.calls[index], capture_error=error)

    record("before", snapshot)
    active.parent_call_index = index
    try:
        result = call()
    except BaseException as exc:
        details = {"type": type(exc).__name__, "message": None, "code": None}
        try:
            details["message"] = str(exc)
            code = getattr(exc, "code", None)
            details["code"] = code if type(code) is str else None
        except BaseException as metadata_error:
            active.calls[index] = replace(
                active.calls[index],
                capture_error="; ".join(
                    filter(
                        None,
                        (
                            active.calls[index].capture_error,
                            f"exception metadata unavailable: {_error_text(metadata_error)}",
                        ),
                    )
                ),
            )
        active.calls[index] = replace(
            active.calls[index],
            call_status="failed",
            exception=details,
        )
        # An observer must not replace an already propagating native exception.
        if isinstance(exc, Exception):
            with suppress(BaseException):
                record("after", snapshot)
        raise
    else:
        active.calls[index] = replace(active.calls[index], call_status="completed")
        record("after", snapshot)
        record("result", lambda: project_result(result))
        return result
    finally:
        active.parent_call_index = parent


def capture_task_check(
    predicate_id: str, snapshot: Callable[[], dict], check: Callable[[], _T]
) -> _T:
    """Snapshot facts, call the native predicate once, and preserve its behavior.

    No active scope means no snapshot or validation. Recorded booleans describe
    the native return only; this observer does not judge scientific success.
    """
    active = _TASK_CHECK_SCOPE.get()
    if active is None or not active.open:
        return check()
    index = len(active.events)
    active.events.append(
        TaskCheck(active.context, index, predicate_id, None, None, None)
    )
    try:
        value = snapshot()
        if not isinstance(predicate_id, str) or not predicate_id:
            raise ValueError("task predicate_id must be nonempty")
        if type(value) is not dict:
            raise TypeError("task snapshot must return a JSON object")
        _require_json_state(value)
        state = json.loads(json.dumps(value, allow_nan=False))
        active.events[index] = replace(active.events[index], state=state)
    except Exception as exc:
        # Ordinary observation failures cannot replace the native result;
        # external cancellation propagates without entering the native check.
        active.events[index] = replace(
            active.events[index], capture_error=_error_text(exc)
        )
    try:
        result = check()
    except BaseException:
        active.events[index] = replace(active.events[index], call_status="failed")
        raise
    error = active.events[index].capture_error
    boolean_result = type(result) in (bool, np.bool_)
    if not boolean_result:
        error = "; ".join(
            filter(None, (error, "native task check did not return bool"))
        )
    active.events[index] = replace(
        active.events[index],
        native_result=bool(result) if boolean_result else None,
        capture_error=error,
        call_status="completed",
    )
    return result


def _vector(value: object, size: int, name: str) -> np.ndarray:
    if (
        not isinstance(value, (list, tuple))
        or len(value) != size
        or any(isinstance(v, bool) or not isinstance(v, Real) for v in value)
    ):
        raise ValueError(f"{name}: expected {size} finite numbers")
    vector = np.asarray(value, dtype=np.float64)
    if not np.isfinite(vector).all():
        raise ValueError(f"{name}: nonfinite pose")
    return vector


def _pose(value: object, name: str) -> tuple[np.ndarray, np.ndarray]:
    if not isinstance(value, Mapping):
        raise ValueError(f"{name}: missing pose")
    position = _vector(value.get("position_xyz"), 3, name)
    quaternion = _vector(value.get("quaternion_wxyz"), 4, name)
    scale = float(np.max(np.abs(quaternion)))
    if scale == 0:
        raise ValueError(f"{name}: zero quaternion")
    quaternion = quaternion / scale
    w, x, y, z = quaternion / np.linalg.norm(quaternion)
    rotation = np.array(
        [
            [1 - 2 * (y * y + z * z), 2 * (x * y - w * z), 2 * (x * z + w * y)],
            [2 * (x * y + w * z), 1 - 2 * (x * x + z * z), 2 * (y * z - w * x)],
            [2 * (x * z - w * y), 2 * (y * z + w * x), 1 - 2 * (x * x + y * y)],
        ]
    )
    return position, rotation


def lift_bottle_geometry(bottle_pose: Mapping, target_pose: Mapping) -> dict:
    """Recompute four strict geometric tests, ignoring upstream success claims."""
    bottle_p, bottle_r = _pose(bottle_pose, "bottle_pose")
    target_p, target_r = _pose(target_pose, "target_pose")
    with np.errstate(over="ignore", invalid="ignore"):
        relative = target_r.T @ (bottle_p - target_p)
    if not np.isfinite(relative).all():
        raise ValueError("relative position is nonfinite")
    alignment = abs(float((target_r.T @ bottle_r)[2, 0]))
    conditions = {
        "relative_x_gt_negative_0_02": bool(relative[0] > -0.02),
        "abs_relative_y_lt_0_1": bool(abs(relative[1]) < 0.1),
        "abs_relative_z_lt_0_001": bool(abs(relative[2]) < 0.001),
        "orientation_alignment_gt_0_99": alignment > 0.99,
    }
    return {
        "geometry_version": GEOMETRY_VERSION,
        "relative_position_xyz": relative.tolist(),
        "abs_relative_rotation_20": alignment,
        "conditions": conditions,
        "geometric_success": all(conditions.values()),
    }


def lift_bottle_early_stop(
    bottle_pose: Mapping, target_pose: Mapping, native_action_count: int
) -> bool:
    """Pinned native early-stop rule, using the action counter, not physics time."""
    if type(native_action_count) is not int or native_action_count < 0:
        raise ValueError("native action count must be a nonnegative integer")
    _, bottle_r = _pose(bottle_pose, "bottle_pose")
    _, target_r = _pose(target_pose, "target_pose")
    return (
        native_action_count > 300 and abs(float((target_r.T @ bottle_r)[0, 0])) > 0.99
    )


def recompute_lift_bottle_checks(document: dict) -> dict:
    """Recompute observed native calls from their raw poses, without a simulator.

    This checks per-call geometry and episode/query association, not whether the
    observer saw every native call or whether failure/budget rules yield the
    declared outcome. Publication identity must be validated by the caller.
    """
    # Local import: the engine uses capture above; offline validation runs only
    # after recording and must not introduce an engine -> validator import cycle.
    from robotactile.evaluation import validate_episode_receipt

    validate_episode_receipt(document, require_cleanup=False)
    context, episode = document["context"], document["episode"]
    if context["task"] != "lift_bottle":
        raise ValueError("lift-bottle task required")
    if "backend_evidence" in episode and (
        episode["backend_evidence"].get("success_predicate_id")
        != LIFT_BOTTLE_PREDICATE_ID
    ):
        raise ValueError("backend does not identify the pinned lift-bottle predicate")
    evidence = episode.get("task_check_evidence")
    if (
        not isinstance(evidence, Mapping)
        or evidence.get("schema") != "robotactile.task-check-evidence.v1"
        or evidence.get("scope") != "observed_native_predicate_calls"
        or not isinstance(evidence.get("events"), list)
        or not evidence["events"]
    ):
        raise ValueError("missing task-check evidence")
    initial_step = document["reset"]["diagnostics"]["native_step_id"]
    steps = episode["native_step_ids"]
    groups: dict[int, int] = {}
    previous_group = -1
    previous_step = 0
    checked = []
    for event in evidence["events"]:
        call_context = TaskCheckContext(**event["context"])
        query = call_context.query_index
        if call_context.episode_id != context["episode_id"]:
            raise ValueError("task-check episode mismatch")
        if call_context.phase == "reset":
            if query is not None or call_context.action_offset != 0:
                raise ValueError("task-check reset context mismatch")
            group, lower, upper = -1, 0, initial_step
        else:
            if type(query) is not int or not 0 <= query < episode["query_count"]:
                raise ValueError("task-check query mismatch")
            offset = episode["inputs"][query]["observation_index"]
            if call_context.action_offset != offset:
                raise ValueError("task-check action offset mismatch")
            count = len(episode["commits"][query]["executed_actions"])
            group = query
            lower = steps[offset - 1] if offset else initial_step
            upper = steps[offset + count - 1]
        if (
            group < previous_group
            or type(event["call_index"]) is not int
            or event["call_index"] != groups.get(group, 0)
        ):
            raise ValueError("task-check call order mismatch")
        groups[group] = groups.get(group, 0) + 1
        previous_group = group
        if event["predicate_id"] != LIFT_BOTTLE_PREDICATE_ID:
            raise ValueError("unsupported lift-bottle predicate ID")
        if (
            event["call_status"] != "completed"
            or event["capture_error"] is not None
            or type(event["native_result"]) is not bool
        ):
            raise ValueError("incomplete task-check observation")
        state = event["state"]
        if (
            not isinstance(state, Mapping)
            or state.get("schema") != "robotactile.univtac-lift-bottle-check-state.v1"
            or type(state.get("native_step_id")) is not int
            or not max(lower, previous_step) <= state["native_step_id"] <= upper
            or type(state.get("native_action_count")) is not int
            or state["native_action_count"] < 0
            or type(state.get("native_success_latched")) is not bool
        ):
            raise ValueError("invalid task-check state or native step binding")
        previous_step = state["native_step_id"]
        geometry = lift_bottle_geometry(
            state.get("bottle_pose"), state.get("target_pose")
        )
        checked.append(
            {
                "context": event["context"],
                "call_index": event["call_index"],
                "native_step_id": previous_step,
                "native_result": event["native_result"],
                **geometry,
            }
        )
    if set(groups) - {-1} != set(range(episode["query_count"])):
        raise ValueError("task-check evidence missing execution queries")
    mismatches = [
        row for row in checked if row["native_result"] != row["geometric_success"]
    ]
    return {
        "schema": "robotactile.task-check-recomputation.v1",
        "scope": "observed_native_predicate_calls",
        "success_predicate_id": LIFT_BOTTLE_PREDICATE_ID,
        "status": "mismatch" if mismatches else "matched",
        "checks_recomputed": len(checked),
        "queries_with_checks": len(set(groups) - {-1}),
        "native_return_mismatches": mismatches,
        "checks": checked,
        "declared_outcome": episode["outcome"],
        "full_physical_trajectory_rejudged": False,
        "scientific_outcome_rejudged": False,
        "formal_results_added": 0,
    }


def corroborate_lift_bottle_trace(
    receipts: Mapping,
    *,
    expected_predicate_id: str,
    expected_native_steps: Sequence[int],
    declared_outcome: str,
) -> dict:
    """Bind and corroborate a complete recorded trace, never infer hidden substeps.

    Caller supplies the independently validated episode's step sequence/outcome
    and frozen predicate identity. A final RUNNING signal is compatible only with
    declared timeout (engine budget clipping); this does not prove the timeout.
    """
    if expected_predicate_id != LIFT_BOTTLE_PREDICATE_ID:
        raise ValueError("unsupported lift-bottle predicate ID")
    if (
        not isinstance(receipts, Mapping)
        or receipts.get("success_predicate_id") != expected_predicate_id
    ):
        raise ValueError("predicate identity mismatch")
    steps = list(expected_native_steps)
    if (
        not steps
        or any(type(step) is not int or step < 0 for step in steps)
        or any(a >= b for a, b in zip(steps, steps[1:], strict=False))
    ):
        raise ValueError("nonempty increasing expected native steps required")
    if declared_outcome not in _TERMINALS:
        raise ValueError("complete declared model outcome required")
    transitions = receipts.get("transitions")
    if not isinstance(transitions, list) or len(transitions) != len(steps):
        raise ValueError("incomplete transition trace")
    geometries = []
    for index, (step, transition) in enumerate(zip(steps, transitions, strict=True)):
        if (
            not isinstance(transition, Mapping)
            or type(transition.get("native_step_id")) is not int
            or transition["native_step_id"] != step
        ):
            raise ValueError("native step binding mismatch")
        signal = transition.get("signal")
        if index < len(steps) - 1:
            if signal != "running":
                raise ValueError("transition after terminal signal")
        elif signal != declared_outcome and not (
            signal == "running" and declared_outcome == "timeout"
        ):
            raise ValueError("terminal signal and declared outcome mismatch")
        diagnostics = transition.get("diagnostics")
        task = diagnostics.get("task") if isinstance(diagnostics, Mapping) else None
        if (
            not isinstance(task, Mapping)
            or task.get("diagnostic_schema") != DIAGNOSTIC_SCHEMA
            or task.get("available") is not True
        ):
            raise ValueError("missing or unsupported task diagnostics")
        geometries.append(
            {
                "native_step_id": step,
                **lift_bottle_geometry(
                    task.get("bottle_pose"), task.get("target_pose")
                ),
            }
        )
    successes = [
        row["native_step_id"] for row in geometries if row["geometric_success"]
    ]
    status = (
        ("corroborated" if successes else "insufficient_evidence")
        if declared_outcome == "success"
        else ("mismatch" if successes else "consistent_no_recorded_success")
    )
    return {
        "schema": "robotactile.recorded-state-geometric-corroboration.v1",
        "scope": "recorded-state geometric corroboration",
        "geometry_version": GEOMETRY_VERSION,
        "success_predicate_id": expected_predicate_id,
        "declared_outcome": declared_outcome,
        "source_terminal_signal": transitions[-1]["signal"],
        "budget_verified": False,
        "status": status,
        "observations_checked": len(steps),
        "geometric_success_steps": successes,
        "terminal_geometric_success": geometries[-1]["geometric_success"],
        "states": geometries,
        "full_physical_trajectory_rejudged": False,
        "formal_results_added": 0,
    }
