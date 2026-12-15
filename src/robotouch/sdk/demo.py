"""Synthetic teaching tasks only. No assets, remote resources or benchmark claims."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import numpy as np

from robotouch import api
from robotouch.kernel.fixtures import make_synthetic_rest_references
from robotouch.noise_contract import materialize_noise_contract
from robotouch.synthetic import StepPolicy

from ._profile import load_default_contract
from .suite import PolicyFactory, _Plan, _run

ACTION_SPEC = "qpos8_next_step"
FPS = 60
_SLOTS = ("left", "right")
_STEPS = 10 * FPS
_PAD_SIDE = 32


class CenteringBackend:
    """Toy task. Each executed position determines the next two clean images."""

    backend_id = "demo-centering-v1"
    action_spec = ACTION_SPEC
    success_predicate_id = "demo-center-within-1-over-64"

    def reset(self, context: api.PolicyEpisodeContext) -> api.ResetReceipt:
        self.context = context
        self.index = 0
        self.q = np.zeros(8, dtype=np.float32)
        self.q[0] = 0.375
        self.sensors = {
            slot: api.OpticalSensor(slot, f"{slot}_rgb", "demo", api.canonical_hash(slot))
            for slot in ("left", "right")
        }
        return api.ResetReceipt(
            context.episode_id, context.initial_seed, context.exogenous_seed,
            api.canonical_hash(self.q), "demo-reset", {"native_step_id": self.index},
        )

    def observe(self) -> api.EvaluationRecord:
        delta = round(96 * float(np.clip(self.q[0], -1, 1)))
        return api.optical_record(
            episode_id=self.context.episode_id,
            task=self.context.task,
            seed=self.context.initial_seed,
            index=self.index,
            time_s=self.index / FPS,
            tactile={
                "left": np.full((32, 32, 3), 128 + delta, dtype=np.uint8),
                "right": np.full((32, 32, 3), 128 - delta, dtype=np.uint8),
            },
            sensors=self.sensors,
            phases={slot: api.ContactPhase.SUSTAINED for slot in self.sensors},
            vision={},
            proprio=self.q,
        )

    @property
    def native_step_id(self) -> int:
        return self.index

    def step(self, action: np.ndarray) -> api.BackendSignal:
        self.q = action.copy()
        self.index += 1
        return self._signal()

    def execute(self, actions: np.ndarray) -> api.ExecutionBatch:
        transitions = []
        for target in actions:
            signal = self.step(target)
            transitions.append(api.BackendTransition(self.observe(), signal, self.index, {}))
            if signal is not api.BackendSignal.RUNNING:
                break  # No extra actions or observations after a terminal state.
        return api.ExecutionBatch(tuple(transitions), len(transitions))

    def _signal(self) -> api.BackendSignal:
        if abs(self.q[0]) <= 1 / 64:
            return api.BackendSignal.SUCCESS
        if abs(self.q[0]) >= 0.5:
            return api.BackendSignal.TASK_FAILURE
        return api.BackendSignal.RUNNING

    def close(self) -> None:
        pass  # This NumPy backend owns no external handles.


class ContactSimulator(CenteringBackend):
    """Move a contact across each pad, then release it before the task ends."""

    backend_id = "demo-contact-v1"
    success_predicate_id = "demo-final-position-within-1-over-64"

    def __init__(self, rest):
        self.rest = rest
        height, width = rest.payload_for(_SLOTS[0]).shape[:2]
        # Keep the original contact path in pad coordinates at either resolution.
        self.y = (np.arange(height) * _PAD_SIDE // height)[:, None]
        self.x = (np.arange(width) * _PAD_SIDE // width)[None, :]

    def reset(self, context):
        receipt = super().reset(context)
        self.sensors = {
            s: api.OpticalSensor(s, f"{s}_raw", "demo", self.rest.calibration_sha256[s])
            for s in _SLOTS
        }
        return receipt

    def observe(self):
        i = self.index
        phase = api.ContactPhase.FREE
        if i == 30:
            phase = api.ContactPhase.ONSET
        elif 30 < i < 480:
            phase = api.ContactPhase.SUSTAINED
        elif i == 480:
            phase = api.ContactPhase.RELEASE
        tactile = {}
        # Both pads have the same texture. Position shifts pressure between them.
        for slot, sign in zip(_SLOTS, (1, -1), strict=True):
            rgb = self.rest.payload_for(slot)
            if 30 <= i < 480:
                cx = 15.5 + 6 * np.sin((i - 30) * np.pi / 150)
                bump = np.exp(-((self.x - cx) ** 2 + (self.y - 15.5) ** 2) / 32)
                gain = 88 + sign * 64 * np.clip(self.q[0], -1, 1)
                rgb = np.clip(np.rint(rgb + gain * bump[..., None] * [1, 0.7, 0.45]), 0, 255)
                rgb = rgb.astype(np.uint8)
            tactile[slot] = rgb
        return api.optical_record(
            episode_id=self.context.episode_id, task=self.context.task,
            seed=self.context.initial_seed, index=i, time_s=i / FPS,
            tactile=tactile, sensors=self.sensors,
            phases={s: phase for s in _SLOTS}, vision={}, proprio=self.q,
        )

    def _signal(self):
        if self.index < _STEPS:
            return api.BackendSignal.RUNNING
        return (api.BackendSignal.SUCCESS if abs(self.q[0]) <= 1 / 64
                else api.BackendSignal.TASK_FAILURE)


class _BalancePolicy(StepPolicy):
    """A stateless NumPy controller that holds position if either input is absent."""

    def __init__(self):
        super().__init__()
        self.identity = api.PolicyIdentity(
            "demo-balance", api.canonical_hash("demo-no-weights"),
            api.canonical_hash({"step": 0.125, "absent": "hold", "rule": "mean-sign"}),
            ACTION_SPEC, consumes_tactile=True, supports_structural_absence=True,
        )

    def infer(self, observation):
        target = observation.proprio.copy()
        left, right = (observation.sensor(s).payload for s in _SLOTS)
        if left is not None and right is not None:
            target[0] -= 0.125 * np.sign(left.mean() - right.mean())
        return api.ActionPlan(ACTION_SPEC, observation.step_index, target[None, :])


def contact_assets(*, scale: int = 1):
    """Return the two synthetic reference pads and their demo-only calibration."""
    base = np.full((_PAD_SIDE, _PAD_SIDE, 3), 96, dtype=np.uint8)
    base[2::4, 2::4] = 164
    if scale != 1:
        base = base.repeat(scale, axis=0).repeat(scale, axis=1)
    rest = replace(
        make_synthetic_rest_references(),
        reference_id="demo-contact-rest",
        payloads={s: base for s in _SLOTS},
        source_artifact_sha256=api.canonical_hash(base),
    )
    calibration = {
        "version": "frozen_contact_scar_v1",
        "source_sha256": api.canonical_hash({"demo": "contact", "base": base}),
        "slots": {
            s: {"center_xy": [0.5, 0.5], "slope": 0.0, "area_fractions": [0.3, 0.6, 0.85]}
            for s in _SLOTS
        },
    }
    return rest, calibration


def _demo_plan(policy_factory: PolicyFactory | None = None) -> _Plan:
    # Dynamic F5 requires at least 48 px. Doubling both axes preserves the
    # original clean values and mean intensity without interpolating markers.
    rest, calibration = contact_assets(scale=2)
    manifests = materialize_noise_contract(
        load_default_contract(), observation_horizon=1 + _STEPS, sample_period_s=1 / FPS,
        operator_seed=17, sensor_slots=_SLOTS, rest_reference_sha256=rest.sha256,
        spatial_calibration=calibration,
    )
    order = ("Clean", *(key for key in manifests if key != "Clean"))
    return _Plan(
        task="demo_contact", profile="synthetic", orders={17: order}, manifests=manifests,
        protocol_sha256=api.canonical_hash({key: m.sha256 if m else None for key, m in manifests.items()}),
        limits=api.EpisodeLimits(max_actions=_STEPS, max_queries=_STEPS),
        rest=rest, instruction="Balance the fingertip loads and hold through release.",
        action_spec=ACTION_SPEC, backend_factory=lambda scope: ContactSimulator(rest),
        policy_factory=policy_factory or (lambda scope: _BalancePolicy()),
    )


def evaluate_demo(*, output_dir: str | Path, policy_factory: PolicyFactory | None = None) -> dict:
    """Exercise all 15 conditions on a synthetic contact, never a formal task."""
    return _run([_demo_plan(policy_factory)], Path(output_dir), "synthetic")
