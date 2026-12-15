from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from enum import Enum
from typing import Any

import numpy as np

from robotactile.kernel.contracts import Array, freeze_array, freeze_value, thaw_value


class RejectionReason(str, Enum):
    """Expected execution refusal, distinct from a broken backend/transport."""

    ACTION_BOUNDS = "action_bounds"
    PLANNER_FAILED = "planner_failed"


class ActionRejectionPolicy(str, Enum):
    """Frozen scoring interpretation; never inferred from the model name."""

    STRICT_V1 = "strict_v1"
    TASK_FAILURE_V1 = "task_failure_v1"


@dataclass(frozen=True)
class ExecutionRejection:
    """An unexecuted suffix after a real transition prefix (possibly empty).

    native_step_id is the unchanged native counter at refusal. Adapters normalize
    refusal facts here; optional ``native`` diagnostics retain backend-specific
    details. No native method name is part of this common execution contract.
    Evidence never authorizes clipping, synthetic steps or retries.
    """

    reason: RejectionReason
    native_step_id: int
    diagnostics: Mapping[str, Any]

    def __post_init__(self) -> None:
        object.__setattr__(self, "reason", RejectionReason(self.reason))
        if type(self.native_step_id) is not int or self.native_step_id < 0:
            raise ValueError("rejection requires a nonnegative native step")
        if not isinstance(self.diagnostics, Mapping):
            raise TypeError("rejection diagnostics must be a mapping")
        object.__setattr__(self, "diagnostics", freeze_value(self.diagnostics))

    def to_dict(self) -> dict:
        return {
            "reason": self.reason.value,
            "native_step_id": self.native_step_id,
            "diagnostics": thaw_value(self.diagnostics),
        }

    def validate_prefix(
        self, requested: Array, executed: int, native_step_id: int
    ) -> None:
        """Cross-check refusal facts without executing or altering any action."""
        if (
            type(executed) is not int
            or not 0 <= executed < len(requested)
            or self.native_step_id != native_step_id
        ):
            raise ValueError("rejection does not follow the executed prefix")
        facts = thaw_value(self.diagnostics)
        if self.reason is RejectionReason.ACTION_BOUNDS:
            rejected = ActionBoundsRejected(
                np.asarray(facts["requested_actions"], dtype=np.float32),
                np.asarray(facts["lower_bounds"], dtype=np.float32),
                np.asarray(facts["upper_bounds"], dtype=np.float32),
            )
            if (
                executed != 0
                or facts.get("executed") is not False
                or not np.array_equal(requested, rejected.actions)
                or facts != thaw_value(rejected.diagnostics)
            ):
                raise ValueError("bounds rejection witness mismatch")
            return
        if (
            facts.get("before_native_step_id") != native_step_id
            or facts.get("after_native_step_id") != native_step_id
            or facts.get("native_step_delta") != 0
            or facts.get("physics_step_delta") != 0
            or facts.get("execution_succeeded") is not False
            or facts.get("batch_row_index") != executed
            or facts.get("validated_transition_count") != executed
            or facts.get("requested_action_count") != len(requested)
            or facts.get("rejected_action") != requested[executed].tolist()
            or facts.get("planner_succeeded") is not False
            or facts.get("task_succeeded") is not False
        ):
            raise ValueError(
                "planner rejection requires explicit unchanged native facts"
            )

    def strict_error(self) -> BackendConversionError:
        """Preserve the old frozen crash policy and stable failure codes."""
        planner = self.reason is RejectionReason.PLANNER_FAILED
        return BackendConversionError(
            "native step continuity mismatch after take_action"
            if planner
            else "actions violate frozen action bounds",
            code="native_step_continuity" if planner else "action_bounds",
            diagnostics=self.diagnostics.get("native", self.diagnostics),
        )


class BackendBoundaryError(ValueError):
    """Deterministic backend contract failure with immutable native evidence."""

    def __init__(
        self,
        message: str,
        *,
        code: str,
        diagnostics: Mapping[str, Any] | None = None,
    ) -> None:
        if not isinstance(code, str) or not code:
            raise ValueError("boundary failure requires a stable code")
        if diagnostics is not None and not isinstance(diagnostics, Mapping):
            raise TypeError("boundary diagnostics must be a mapping")
        super().__init__(message)
        self.code = code
        self.diagnostics = freeze_value({} if diagnostics is None else diagnostics)


class BackendConversionError(BackendBoundaryError):
    """Conversion rejection before accepting a backend transition."""

    def __init__(
        self,
        message: str,
        *,
        code: str = "conversion_error",
        diagnostics: Mapping[str, Any] | None = None,
    ) -> None:
        super().__init__(message, code=code, diagnostics=diagnostics)


class ActionBoundsRejected(BackendConversionError):
    """A finite float32 batch rejected before any simulator side effect."""

    def __init__(self, actions: Array, lower: Array, upper: Array) -> None:
        if (
            actions.dtype != np.float32
            or actions.ndim != 2
            or actions.shape[0] < 1
            or actions.shape[1] != 8
            or lower.shape != (8,)
            or upper.shape != (8,)
            or not np.isfinite(actions).all()
            or not np.isfinite(lower).all()
            or not np.isfinite(upper).all()
            or np.any(lower >= upper)
        ):
            raise ValueError(
                "bounds rejection requires a finite canonical action batch"
            )
        self.actions = freeze_array(actions, np.float32)
        self.lower = freeze_array(lower, np.float32)
        self.upper = freeze_array(upper, np.float32)
        violations = (self.actions < self.lower) | (self.actions > self.upper)
        if not np.any(violations):
            raise ValueError("bounds rejection requires an actual bound violation")
        row, axis = (int(index) for index in np.argwhere(violations)[0])
        super().__init__(
            "actions violate frozen action bounds: "
            f"row={row} axis={axis} value={float(self.actions[row, axis]):.9g} "
            f"lower={float(self.lower[axis]):.9g} "
            f"upper={float(self.upper[axis]):.9g} "
            f"count={int(np.count_nonzero(violations))}",
            code="action_bounds",
            diagnostics={
                "requested_actions": self.actions.tolist(),
                "lower_bounds": self.lower.tolist(),
                "upper_bounds": self.upper.tolist(),
                "violating_coordinates": np.argwhere(violations).tolist(),
                "executed": False,
            },
        )


class N0ObservedTactileMode(str, Enum):
    """How the released N0 policy receives observed tactile conditioning."""

    REQUIRED = "required_v1"
    ABSENT = "observed_tactile_absent_v1"
