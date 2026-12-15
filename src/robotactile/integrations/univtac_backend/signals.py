"""Strict UniVTAC terminal-signal normalization."""

from __future__ import annotations

import json
from typing import Any, Tuple

import numpy as np

from robotactile.integrations.univtac_backend.contracts import (
    EARLY_STOP_NONE_IS_FALSE_TASK_IDS,
    UniVTACContractError,
)
from robotactile.model_support.closed_loop.contracts import BackendSignal


def strict_bool(value: Any, name: str) -> bool:
    if type(value) is bool:
        return value
    if isinstance(value, np.bool_):
        return bool(value)
    raise UniVTACContractError(f"{name} must be bool")


def action_result(value: Any) -> Tuple[bool, bool]:
    if not isinstance(value, (tuple, list)) or len(value) != 2:
        raise UniVTACContractError(
            "take_action must return (execution_success, eval_success)"
        )
    return (
        strict_bool(value[0], "take_action execution_success"),
        strict_bool(value[1], "take_action eval_success"),
    )


def early_stop_result(value: Any, task_id: str) -> bool:
    if value is None and task_id in EARLY_STOP_NONE_IS_FALSE_TASK_IDS:
        return False
    return strict_bool(value, "check_early_stop")


def capture_terminal_facts(
    task: Any, *, task_id: str, early_stop_capable: bool
) -> dict[str, Any]:
    """Observe native flags on a rejected call without inventing a terminal verdict.

    Unavailable predicates remain unknown and retain their error. These facts
    cannot authorize zero-action success or substitute the frozen success profile.
    """

    facts: dict[str, Any] = {}
    errors: dict[str, str] = {}
    readers = {
        "official_success_check": lambda: strict_bool(
            task.check_success(), "check_success"
        ),
        "plan_success": lambda: strict_bool(task.plan_success, "task.plan_success"),
    }
    if early_stop_capable:
        readers["early_stop"] = lambda: early_stop_result(
            task.check_early_stop(), task_id
        )
    else:
        facts["early_stop"] = None
    facts["early_stop_capable"] = early_stop_capable
    for name, reader in readers.items():
        try:
            facts[name] = reader()
        except Exception as exc:
            facts[name] = None
            errors[name] = f"{type(exc).__name__}: {exc}"
    # Passive native control facts distinguish planner rejection from a terminal
    # short-circuit. They never grant a zero-step transition or change cadence.
    controls = {
        "take_action_count": lambda: getattr(task, "take_action_cnt", None),
        "native_action_limit": lambda: getattr(
            getattr(task, "cfg", None), "step_lim", None
        ),
        "latched_success": lambda: getattr(task, "eval_success", None),
        "last_plan": lambda: getattr(task, "_robotactile_n0_last_plan", None),
    }
    for name, reader in controls.items():
        try:
            # Snapshot the small native plan, never live tensors or mutable refs.
            facts[name] = json.loads(json.dumps(reader(), allow_nan=False))
        except Exception as exc:
            facts[name] = None
            errors[name] = f"{type(exc).__name__}: {exc}"
    facts["predicate_errors"] = errors
    return facts


def resolve_backend_signal(
    *,
    success: bool,
    execution_success: bool,
    plan_success: bool,
    early_stop: bool,
    horizon_reached: bool,
) -> BackendSignal:
    if success:
        return BackendSignal.SUCCESS
    if not execution_success or not plan_success:
        return BackendSignal.TASK_FAILURE
    if early_stop:
        return BackendSignal.EARLY_STOP
    if horizon_reached:
        return BackendSignal.TIMEOUT
    return BackendSignal.RUNNING
