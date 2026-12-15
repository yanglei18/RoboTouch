"""Closed-loop adapter for the official UniVTAC ``policy_last.ckpt`` family.

This module is deliberately separate from :mod:`act`: an official UniVTAC ACT
artifact must never be presented as the qualified StrictACT ``policy_best``
runtime.  It contains no torch or upstream imports.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from enum import Enum
from types import MappingProxyType
from typing import Optional, Protocol, Tuple

import numpy as np

from robotactile.adapter_config import ConfigField, NativeAdapterSpec
from robotactile.kernel.contracts import Array, ObservationRecord
from robotactile.model_support.closed_loop.contracts import (
    ACTION_SPEC,
    ActionPlan,
    PolicyEpisodeContext,
    PolicyExecution,
    PolicyIdentity,
)
from robotactile.model_support.policies.act import preprocess_camera, preprocess_tactile


class OfficialACTProfile(str, Enum):
    """Artifact profiles published in the shared UniVTAC checkpoint tree."""

    UNIVTAC = "univtac"
    VISION_ONLY = "vision_only"


@dataclass(frozen=True)
class _ProfileSpec:
    config_name: str
    config_sha256: str
    camera_names: Tuple[str, ...]
    tactile_names: Tuple[str, ...]


_PROFILE_SPECS: Mapping[OfficialACTProfile, _ProfileSpec] = MappingProxyType(
    {
        OfficialACTProfile.UNIVTAC: _ProfileSpec(
            "train_config.yml",
            "acdab30e50fa7280918804c4a196f75a6db6e854a3c7a86a0ddd84791c533397",
            ("cam_high",),
            ("tac_left", "tac_right"),
        ),
        OfficialACTProfile.VISION_ONLY: _ProfileSpec(
            "train_config_vision.yml",
            "427c54337b56b0958606de4a235b6e13527877f75c21c2939045b5a6b1375cc2",
            ("cam_high",),
            (),
        ),
    }
)


_TASK_IDS = frozenset(
    {
        "grasp_classify",
        "insert_HDMI",
        "insert_hole",
        "insert_tube",
        "lift_bottle",
        "lift_can",
        "pull_out_key",
        "put_bottle_in_shelf",
    }
)


class OfficialUniVTACACTRuntime(Protocol):
    """Minimal upstream ``ACT`` inference boundary used by this adapter."""

    def reset(self) -> None: ...

    def get_action(self, observation: Mapping[str, object]) -> Array: ...


RuntimeInputTransform = Callable[[Mapping[str, Array]], Mapping[str, object]]


class _PolicyState(str, Enum):
    NEW = "new"
    READY = "ready"
    AWAITING_COMMIT = "awaiting_commit"
    ABORTED = "aborted"
    CLOSED = "closed"


def _identity_transform(value: Mapping[str, Array]) -> Mapping[str, object]:
    return value


class OfficialUniVTACACTPolicy:
    """One-step qpos8 policy around the official upstream ``ACT`` runtime."""

    def __init__(
        self,
        identity: PolicyIdentity,
        runtime: OfficialUniVTACACTRuntime,
        *,
        artifact_task: str,
        profile: OfficialACTProfile,
        input_transform: RuntimeInputTransform = _identity_transform,
    ) -> None:
        if type(identity) is not PolicyIdentity:
            raise TypeError("identity must be an exact PolicyIdentity")
        if identity.action_spec != ACTION_SPEC:
            raise ValueError("official ACT requires qpos8_next_step")
        normalized_profile = (
            profile
            if isinstance(profile, OfficialACTProfile)
            else OfficialACTProfile(profile)
        )
        tactile = normalized_profile is OfficialACTProfile.UNIVTAC
        if (
            identity.consumes_tactile is not tactile
            or identity.supports_structural_absence is tactile
        ):
            raise ValueError("official ACT profile capabilities mismatch identity")
        if not isinstance(artifact_task, str) or not artifact_task:
            raise ValueError("official ACT artifact task must be non-empty")
        if not callable(input_transform):
            raise TypeError("input_transform must be callable")
        self.identity = identity
        self.profile = normalized_profile
        self._runtime = runtime
        self._artifact_task = artifact_task
        self._input_transform = input_transform
        self._state = _PolicyState.NEW
        self._context: Optional[PolicyEpisodeContext] = None
        self._pending_plan: Optional[ActionPlan] = None

    def reset(self, context: PolicyEpisodeContext) -> None:
        if self._state is _PolicyState.CLOSED:
            raise RuntimeError("closed official ACT policy cannot reset")
        if type(context) is not PolicyEpisodeContext:
            raise TypeError("context must be an exact PolicyEpisodeContext")
        if context.action_spec != self.identity.action_spec:
            raise ValueError("context action spec does not match policy identity")
        if context.task != self._artifact_task:
            raise ValueError("context task does not match official ACT artifact task")
        self._runtime.reset()
        self._context = context
        self._pending_plan = None
        self._state = _PolicyState.READY

    def _validate_observation(self, observation: ObservationRecord) -> None:
        if type(observation) is not ObservationRecord:
            raise TypeError("official ACT infer accepts only exact ObservationRecord")
        if self._state is not _PolicyState.READY or self._context is None:
            raise RuntimeError("official ACT infer requires reset and completed commit")
        if (
            observation.episode_id != self._context.episode_id
            or observation.task != self._context.task
            or observation.seed != self._context.initial_seed
        ):
            raise ValueError("official ACT observation identity mismatch")
        if observation.proprio.shape != (8,):
            raise ValueError("official ACT proprio must have exact shape (8,)")
        if observation.proprio.dtype != np.float32:
            raise TypeError("official ACT proprio must use exact float32")
        if not np.isfinite(observation.proprio).all():
            raise ValueError("official ACT proprio must be finite")

    def _encode(self, observation: ObservationRecord) -> Mapping[str, Array]:
        self._validate_observation(observation)
        if "top" not in observation.vision:
            raise ValueError("official ACT observation requires vision['top']")
        encoded: dict[str, Array] = {
            "cam_high": preprocess_camera(observation.vision["top"]),
            "qpos": np.ascontiguousarray(observation.proprio.copy()),
        }
        if self.profile is OfficialACTProfile.VISION_ONLY:
            return encoded
        for slot_id, key in (("left", "tac_left"), ("right", "tac_right")):
            sensor = observation.sensor(slot_id)
            if not sensor.payload_present or sensor.payload is None:
                raise ValueError("official UniVTAC ACT requires both tactile payloads")
            encoded[key] = preprocess_tactile(sensor.payload, slot_id)
        return encoded

    def infer(self, observation: ObservationRecord) -> ActionPlan:
        encoded = self._encode(observation)
        runtime_input = self._input_transform(encoded)
        self._state = _PolicyState.ABORTED
        action = self._runtime.get_action(runtime_input)
        if not isinstance(action, np.ndarray):
            raise TypeError("official ACT output must be a numpy array")
        if action.dtype != np.float32:
            raise TypeError("official ACT output must use exact float32")
        if action.shape != (1, 8):
            raise ValueError("official ACT output must have exact shape (1, 8)")
        if not np.isfinite(action).all():
            raise ValueError("official ACT output must be finite")
        plan = ActionPlan(ACTION_SPEC, observation.step_index, action)
        self._pending_plan = plan
        self._state = _PolicyState.AWAITING_COMMIT
        return plan

    def commit(self, execution: PolicyExecution) -> None:
        if (
            self._state is not _PolicyState.AWAITING_COMMIT
            or self._pending_plan is None
        ):
            raise RuntimeError("official ACT commit requires one pending inference")
        if type(execution) is not PolicyExecution:
            raise TypeError("execution must be an exact PolicyExecution")
        if execution.action_plan_sha256 != self._pending_plan.sha256:
            raise ValueError("execution does not match the pending action plan")
        expected = self._pending_plan.actions[: execution.executed_actions.shape[0]]
        if not np.array_equal(execution.executed_actions, expected):
            raise ValueError("executed actions do not match the pending action plan")
        self._pending_plan = None
        self._state = _PolicyState.READY

    def abort(self, reason_code: str) -> None:
        if not isinstance(reason_code, str) or not reason_code:
            raise ValueError("abort reason code must be non-empty")
        if self._state is _PolicyState.CLOSED:
            return
        self._pending_plan = None
        self._state = _PolicyState.ABORTED

    def close(self) -> None:
        if self._state is _PolicyState.CLOSED:
            return
        close = getattr(self._runtime, "close", None)
        if callable(close):
            close()
        self._pending_plan = None
        self._context = None
        self._state = _PolicyState.CLOSED


CONFIG = NativeAdapterSpec(
    OfficialUniVTACACTPolicy,
    "runtime",
    {
        "artifact_task": ConfigField("str"),
        "profile": ConfigField("OfficialACTProfile"),
    },
)


__all__ = ["OfficialACTProfile", "OfficialUniVTACACTPolicy"]
