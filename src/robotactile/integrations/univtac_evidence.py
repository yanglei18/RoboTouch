"""Passive UniVTAC execution and lift-bottle check capture, model-independent.

Used by the optional UniVTAC integration: install before backend.reset and
restore before backend.close. No extra check, observe, render or physics step.
This records invoked calls, not complete physical-trajectory/scoring evidence.
"""

from __future__ import annotations

from collections.abc import Mapping
from numbers import Integral

import numpy as np

from robotactile.task_evidence import (
    LIFT_BOTTLE_PREDICATE_ID,
    capture_native_call,
    capture_task_check,
)

_ABSENT = object()


class UniVTACExecutionCapture:
    """Observe original take_action/plan_arm calls without adding simulator work."""

    def __init__(self, task: object) -> None:
        self.task = task
        self.hooks = []
        try:
            self._install(
                task, "take_action", "univtac.take_action.v1", self._action_result
            )
            self._install(
                # Bind the same manager used by the pinned native action path.
                task._robot_manager,
                "plan_arm",
                "univtac.plan_arm.v1",
                self._plan_result,
            )
        except BaseException:
            self.close()
            raise

    def _snapshot(self, name, args, kwargs) -> dict:
        task = self.task
        counts = (task.take_action_cnt, task.step_count)
        if any(
            isinstance(n, bool) or not isinstance(n, Integral) or n < 0 for n in counts
        ):
            raise ValueError("native counters must be nonnegative integers")
        state = {
            "native_action_count": int(counts[0]),
            "native_step_id": int(counts[1]),
            "action_execution_contract": getattr(
                task, "_robotactile_n0_action_execution_contract", None
            ),
        }
        if name == "take_action":
            action = args[0] if args else kwargs["action"]
            # The pinned EE8 wrapper is indexable, not NumPy-convertible. Use
            # the native scalar access contract (also valid for qpos8 tensors),
            # without replacing or modifying the object passed to take_action.
            state["action"] = [float(action[index]) for index in range(8)]
        else:
            pose = args[0] if args else kwargs["target_pose"]
            state["target_pose"] = {
                "position_xyz": np.asarray(pose.p, dtype=np.float64).tolist(),
                "quaternion_wxyz": np.asarray(pose.q, dtype=np.float64).tolist(),
            }
        return state

    @staticmethod
    def _plan_result(value) -> dict:
        # Preserve missing/non-mapping/status facts, including rejection. Do not
        # turn a rejected plan into a trajectory, success flag or retry.
        mapping = isinstance(value, Mapping)
        return {
            "is_mapping": mapping,
            "status_present": mapping and "status" in value,
            "status": value.get("status") if mapping else None,
        }

    @staticmethod
    def _action_result(value) -> dict:
        if (
            not isinstance(value, tuple)
            or len(value) != 2
            or any(type(v) not in (bool, np.bool_) for v in value)
        ):
            raise ValueError("take_action did not return two exact booleans")
        return {"execution_return": bool(value[0]), "success_return": bool(value[1])}

    def _install(self, owner, name, operation_id, project) -> None:
        previous = vars(owner).get(name, _ABSENT)
        original = getattr(owner, name)
        if not callable(original):
            raise TypeError(f"{name} must be callable")

        def observed(*args, **kwargs):
            return capture_native_call(
                operation_id,
                lambda: self._snapshot(name, args, kwargs),
                lambda: original(*args, **kwargs),
                project,
            )

        setattr(owner, name, observed)
        self.hooks.append((owner, name, previous, observed))

    def close(self) -> None:
        changed = []
        while self.hooks:
            owner, name, previous, observed = self.hooks.pop()
            if vars(owner).get(name) is not observed:
                changed.append(name)
            elif previous is _ABSENT:
                delattr(owner, name)
            else:
                setattr(owner, name, previous)
        if changed:
            raise RuntimeError(f"native capture methods changed: {', '.join(changed)}")


class LiftBottleCheckCapture:
    """Observe this task's existing check_success without changing its result."""

    def __init__(self, task: object, predicate_id: str) -> None:
        if predicate_id != LIFT_BOTTLE_PREDICATE_ID:
            raise ValueError("unsupported lift-bottle predicate ID")
        self.task = task
        self.previous = vars(task).get("check_success", _ABSENT)
        check = task.check_success
        if not callable(check):
            raise TypeError("task.check_success must be callable")
        self.closed = False

        def observed(*args, **kwargs):
            return capture_task_check(
                predicate_id, self.snapshot, lambda: check(*args, **kwargs)
            )

        self.observed = observed
        task.check_success = observed

    def snapshot(self) -> dict:
        def counter(value):
            if isinstance(value, bool) or not isinstance(value, Integral) or value < 0:
                raise ValueError("native counters must be nonnegative integers")
            return int(value)

        def pose(value):
            return {
                "position_xyz": np.asarray(value.p, dtype=np.float64).tolist(),
                "quaternion_wxyz": np.asarray(value.q, dtype=np.float64).tolist(),
            }

        task = self.task
        return {
            "schema": "robotactile.univtac-lift-bottle-check-state.v1",
            "native_step_id": counter(task.step_count),
            "native_action_count": counter(task.take_action_cnt),
            "native_success_latched": task.eval_success,
            "bottle_pose": pose(task.bottle.get_pose()),
            "target_pose": pose(task.target_pose),
        }

    def close(self) -> None:
        if self.closed:
            return
        self.closed = True
        if vars(self.task).get("check_success") is not self.observed:
            # Never overwrite a replacement installed by the owning integration.
            raise RuntimeError("task.check_success changed while capture was active")
        if self.previous is _ABSENT:
            del self.task.check_success
        else:
            self.task.check_success = self.previous
