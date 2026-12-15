"""Explicit, optional adapter for the historical RoboTactile native runtime.

Only the explicit LegacyBackendBridge imports robotactile_benchmark to convert
caller-supplied old objects. Frozen request deployment does not. Existing deployments keep their selected
runtime and frozen reset semantics; new backends use the public contracts
directly. This module implements no execution loop, faults, scoring or scheduler.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import fields
from importlib import import_module
from pathlib import Path
from typing import Protocol

from robotactile.integrations.univtac import (
    ObservedBackend,
    PairedSession,
    create_native_backend,
)
from robotactile.integrations.univtac_backend.contracts import (
    UniVTACBackendConfig,
    UniVTACTaskSpec,
)
from robotactile.integrations.univtac_backend.observation import (
    DepthPhaseTracker,
    UniVTACAliasManifest,
)
from robotactile.integrations.univtac_backend.reset import validate_initial_state
from robotactile.integrations.univtac_requests.identity import (
    expected_model_config_sha256,
    validate_official_n0_release_request,
)
from robotactile.kernel.contracts import (
    Array,
    ContactPhase,
    EvaluationRecord,
    ObservationRecord,
    SensorObservation,
    SensorProvenance,
    canonical_hash,
)
from robotactile.model_support.closed_loop.contracts import (
    BackendSignal,
    BackendTransition,
    ExecutionBatch,
    PolicyEpisodeContext,
    ResetReceipt,
)
from robotactile.resources import ResourceScope


class NativeBackend(Protocol):
    backend_id: str
    action_spec: str
    success_predicate_id: str

    def reset(self, context: object) -> object: ...
    def observe(self) -> object: ...
    def execute(self, actions: Array) -> object: ...
    def close(self) -> None: ...


def _require(value: object, expected: type) -> None:
    if type(value) is not expected:
        raise TypeError(f"expected exact {expected.__module__}.{expected.__name__}")


def _legacy_module(name: str):
    """Fail at the opt-in boundary, without swallowing a broken dependency."""
    try:
        return import_module("robotactile_benchmark." + name)
    except ModuleNotFoundError as error:
        if error.name != "robotactile_benchmark":
            raise
        raise ModuleNotFoundError(
            "This compatibility bridge requires the selected legacy RoboTactile "
            "src directory on PYTHONPATH. It is not bundled or installed by "
            "robotactile-next. New integrations can supply public backend "
            "factories directly to robotactile.integrations.univtac.create_backend.",
            name=error.name,
        ) from error


def validate_n0_request(request: object, manifest: dict) -> None:
    """Bind historical request semantics to already verified N0 assets."""
    validate_official_n0_release_request(request)
    config_sha256 = expected_model_config_sha256(request, manifest["config_sha256"])
    if request.output_dir is None:
        raise ValueError("official N0 execution requires request.output_dir")
    expected = {
        "task_id": manifest["task_id"],
        "checkpoint_sha256": manifest["checkpoint_sha256"],
        "config_sha256": config_sha256,
        "n0_source_commit": manifest["external_commit"],
        "n0_normalizer_sha256": manifest["normalizer_sha256"],
        "n0_serve_bundle_sha256": manifest["serve_bundle_sha256"],
        "n0_prompt_manifest_sha256": manifest["prompt_manifest_sha256"],
    }
    for name, value in expected.items():
        if getattr(request, name) != value:
            raise ValueError(f"live request {name} does not match N0 manifest")


def validate_model_request(request: object, manifest: object) -> None:
    """Only historical request identity conversion; no old asset/native loader."""
    model = request.policy_kind.value
    if request.output_dir is None:
        raise ValueError("released model requires request.output_dir")
    expected = {
        "task_id": manifest.task_id,
        "checkpoint_sha256": manifest.checkpoint_sha256,
        "config_sha256": manifest.config_sha256,
    }
    if model == "act":
        expected["config_sha256"] = expected_model_config_sha256(
            request, manifest.config_sha256
        )
        profile = "vision_only" if request.condition.value == "no_touch" else "univtac"
        if (
            manifest.profile.value != profile
            or request.upstream_root != manifest.upstream_root
            or not request.act_device_name
        ):
            raise ValueError("ACT request profile/source/device mismatch")
    else:
        expected.update(
            {
                "n0_source_commit": manifest.external_commit,
                "n0_normalizer_sha256": manifest.normalizer_sha256,
                "n0_serve_bundle_sha256": manifest.serve_bundle_sha256,
                "n0_prompt_manifest_sha256": manifest.prompt_manifest_sha256,
            }
        )
    for field, value in expected.items():
        if getattr(request, field) != value:
            raise ValueError(f"live request {field} does not match {model} manifest")


class LegacyBackendBridge:
    """Convert contracts only; the common engine retains returned diagnostics."""

    def __init__(self, backend: NativeBackend) -> None:
        self._records = _legacy_module("contracts")
        self._loop = _legacy_module("closed_loop.contracts")
        self._backend = backend
        self.backend_id = backend.backend_id
        self.action_spec = backend.action_spec
        self.success_predicate_id = backend.success_predicate_id

    def _record(self, value: object) -> EvaluationRecord:
        legacy = self._records
        _require(value, legacy.EvaluationRecord)
        obs = value.observation
        _require(obs, legacy.ObservationRecord)
        sensors = []
        for sensor in obs.tactile:
            _require(sensor, legacy.SensorObservation)
            sensors.append(
                SensorObservation(
                    sensor.slot_id,
                    sensor.payload,
                    sensor.payload_present,
                    sensor.declared_validity,
                    sensor.delivery_index,
                    sensor.delivery_time_s,
                    sensor.visible_source_time_s,
                    sensor.frame_id,
                    sensor.calibration_id,
                )
            )
        provenance = []
        for item in value.provenance:
            _require(item, legacy.SensorProvenance)
            _require(item.phase, legacy.ContactPhase)
            provenance.append(
                SensorProvenance(
                    item.slot_id,
                    item.physical_source_id,
                    item.source_index,
                    item.source_time_s,
                    item.payload_sha256,
                    item.calibration_sha256,
                    ContactPhase(item.phase.value),
                    item.active_fault_ids,
                )
            )
        result = EvaluationRecord(
            ObservationRecord(
                obs.episode_id,
                obs.task,
                obs.seed,
                obs.step_index,
                tuple(sensors),
                obs.vision,
                obs.proprio,
            ),
            tuple(provenance),
            value.clean_record_sha256,
            value.delivered_record_sha256,
        )
        if canonical_hash(result) != legacy.canonical_hash(value):
            raise ValueError("legacy observation changed during conversion")
        return result

    def reset(self, context: PolicyEpisodeContext) -> ResetReceipt:
        _require(context, PolicyEpisodeContext)
        legacy_context = self._loop.PolicyEpisodeContext(
            context.episode_id,
            context.task,
            context.initial_seed,
            context.exogenous_seed,
            context.instruction,
            context.action_spec,
        )
        value = self._backend.reset(legacy_context)
        _require(value, self._loop.ResetReceipt)
        return ResetReceipt(
            value.episode_id,
            value.initial_seed,
            value.exogenous_seed,
            value.simulator_state_sha256,
            value.native_reset_id,
            value.diagnostics,
        )

    def observe(self) -> EvaluationRecord:
        return self._record(self._backend.observe())

    def execute(self, actions: Array) -> ExecutionBatch:
        value = self._backend.execute(actions)
        _require(value, self._loop.ExecutionBatch)
        transitions = []
        for item in value.transitions:
            _require(item, self._loop.BackendTransition)
            _require(item.signal, self._loop.BackendSignal)
            transitions.append(
                BackendTransition(
                    self._record(item.clean_record),
                    BackendSignal(item.signal.value),
                    item.native_step_id,
                    item.diagnostics,
                )
            )
        return ExecutionBatch(tuple(transitions), value.executed_action_count)

    def close(self) -> None:
        self._backend.close()


# Kept as an import alias for deployments; the implementation uses new contracts.
LegacyUniVTACBackend = ObservedBackend


def _native_config(config: object) -> UniVTACBackendConfig:
    """Translate frozen values once, never execute an old backend/runner."""

    def values(value: object, cls: type) -> dict:
        return {field.name: getattr(value, field.name) for field in fields(cls)}

    if type(config) is UniVTACBackendConfig:
        return config
    payload = values(config, UniVTACBackendConfig)
    payload["task"] = UniVTACTaskSpec(**values(config.task, UniVTACTaskSpec))
    payload["aliases"] = UniVTACAliasManifest(
        **values(config.aliases, UniVTACAliasManifest)
    )
    payload["phase_tracker"] = DepthPhaseTracker(
        **values(config.phase_tracker, DepthPhaseTracker)
    )
    translated = UniVTACBackendConfig(**payload)
    if translated.sha256 != config.sha256:
        raise ValueError("native config changed during compatibility conversion")
    return translated


def create_univtac_backend(
    scope: ResourceScope,
    *,
    config: object,
    upstream_root: Path,
    initial_seed: int,
    launcher_args: object,
    device: str,
    action_execution_contract: str,
    runtime_dir: Path,
    success_predicate_id: str,
    stage_observer: Callable[[str], None],
    capture_task_checks: bool = False,
    paired_session: PairedSession | None = None,
) -> LegacyUniVTACBackend:
    """Convert a historical config, then use the installed native integration."""
    return create_native_backend(
        scope,
        config=_native_config(config),
        upstream_root=upstream_root,
        initial_seed=initial_seed,
        launcher_args=launcher_args,
        device=device,
        action_execution_contract=action_execution_contract,
        runtime_dir=runtime_dir,
        success_predicate_id=success_predicate_id,
        stage_observer=stage_observer,
        capture_task_checks=capture_task_checks,
        **({} if paired_session is None else {"paired_session": paired_session}),
    )


def validate_reset(receipt: ResetReceipt, initial_state_policy: object) -> None:
    """Apply the selected historical reset contract without changing its policy."""
    validate_initial_state(receipt.diagnostics, initial_state_policy)
