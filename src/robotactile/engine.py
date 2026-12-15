"""One cooperative episode loop for step and chunk policies.

Policy commits retain one observation per executed action. An explicit backend
profile can additionally supply real intermediate sensor samples; they advance
the frozen fault state without adding actions or policy queries.
"""

from __future__ import annotations

import json
import math
import time
from collections.abc import Callable
from contextlib import suppress
from dataclasses import asdict, dataclass

import numpy as np

from robotactile.faults import FaultSession
from robotactile.input_evidence import ForwardInput
from robotactile.kernel.closed_loop.delivery import DeliveryFinalization
from robotactile.kernel.contracts import EvaluationRecord, canonical_hash, thaw_value
from robotactile.kernel.manifests import FaultManifest
from robotactile.kernel.rest_references import RestReferenceBundle
from robotactile.model_support.closed_loop.contracts import (
    ActionPlan,
    BackendSignal,
    ExecutionBatch,
    InvalidActionPolicy,
    PolicyEpisodeContext,
    PolicyExecution,
    ResetReceipt,
)
from robotactile.model_support.closed_loop.interfaces import (
    ClosedLoopPolicy,
    SimulationBackend,
)
from robotactile.model_support.execution.contracts import (
    ActionBoundsRejected,
    ActionRejectionPolicy,
    BackendBoundaryError,
    ExecutionRejection,
    RejectionReason,
)
from robotactile.observation_archive import (
    evaluation_metadata_to_dict,
    observation_to_dict,
    rest_reference_to_dict,
)
from robotactile.resources import ResourceScope
from robotactile.results import Failure, FailureKind, execution_failure
from robotactile.session import InferenceSession, InputReceipt
from robotactile.task_evidence import (
    NativeCall,
    TaskCheck,
    TaskCheckContext,
    backend_evidence_scope,
    capture_native_call,
)


class EpisodeError(RuntimeError):
    """Explicit execution/protocol failure; never inferred from log strings."""

    def __init__(self, code: str, message: str = "") -> None:
        self.code = code
        super().__init__(message or code)


@dataclass(frozen=True)
class EpisodeLimits:
    max_actions: int
    max_queries: int
    invalid_action_policy: str = "crash_v1"
    scoring_wall_timeout_s: float | None = None
    action_rejection_policy: str = "strict_v1"

    def __post_init__(self) -> None:
        for value in (self.max_actions, self.max_queries):
            if type(value) is not int or value < 1:
                raise ValueError("episode limits must be positive integers")
        InvalidActionPolicy(self.invalid_action_policy)
        ActionRejectionPolicy(self.action_rejection_policy)
        if (
            self.action_rejection_policy != "strict_v1"
            and self.invalid_action_policy != "crash_v1"
        ):
            raise ValueError(
                "use the common rejection policy OR a legacy bounds policy"
            )
        if self.scoring_wall_timeout_s is not None and (
            type(self.scoring_wall_timeout_s) not in (int, float)
            or not math.isfinite(self.scoring_wall_timeout_s)
            or self.scoring_wall_timeout_s <= 0
        ):
            raise ValueError("scoring wall timeout must be finite and positive")

    def to_dict(self) -> dict:
        result = {"max_actions": self.max_actions, "max_queries": self.max_queries}
        if self.invalid_action_policy != "crash_v1":
            result["invalid_action_policy"] = self.invalid_action_policy
        if self.scoring_wall_timeout_s is not None:
            result["scoring_wall_timeout_s"] = self.scoring_wall_timeout_s
        if self.action_rejection_policy != "strict_v1":
            result["action_rejection_policy"] = self.action_rejection_policy
        return result

    @classmethod
    def from_semantics(cls, semantics: dict) -> EpisodeLimits:
        return cls(
            **{k: semantics[k] for k in cls.__dataclass_fields__ if k in semantics}
        )


@dataclass(frozen=True)
class EpisodeSpec:
    """Lazy components for the public loop; factories acquire through its scope."""

    context: PolicyEpisodeContext
    limits: EpisodeLimits
    backend_factory: Callable[[ResourceScope], SimulationBackend]
    policy_factory: Callable[[ResourceScope], ClosedLoopPolicy]
    fault: FaultManifest | None = None
    rest_references: RestReferenceBundle | None = None

    fault_session: FaultSession | None = None
    retain_observations: bool = False
    reset_validator: Callable[[ResetReceipt], None] | None = None

    def __post_init__(self) -> None:
        if type(self.retain_observations) is not bool:
            raise TypeError("retain_observations must be a bool")
        if not isinstance(self.context, PolicyEpisodeContext) or not isinstance(
            self.limits, EpisodeLimits
        ):
            raise TypeError("typed episode context and limits required")
        if not callable(self.backend_factory) or not callable(self.policy_factory):
            raise TypeError("episode factories must be callable")
        if self.reset_validator is not None and not callable(self.reset_validator):
            raise TypeError("reset_validator must be callable or None")
        if self.fault is not None and not isinstance(self.fault, FaultManifest):
            raise TypeError("fault must be a FaultManifest")
        if self.fault_session is not None and (
            self.fault is not None or self.rest_references is not None
        ):
            raise ValueError("provide a fault session OR a manifest/rest bundle")


@dataclass(frozen=True)
class BackendExecutionReceipt:
    """One returned batch, retained before delivery or policy commit can fail."""

    query_index: int
    action_offset: int
    requested_action_count: int
    batch: ExecutionBatch

    def to_dict(self) -> dict:
        result = {
            "query_index": self.query_index,
            "action_offset": self.action_offset,
            "requested_action_count": self.requested_action_count,
            "executed_action_count": self.batch.executed_action_count,
            "transitions": [
                {
                    "native_step_id": transition.native_step_id,
                    "signal": transition.signal.value,
                    "diagnostics": thaw_value(transition.diagnostics),
                    **({"source_observations": [
                        {"native_step_id": sample.native_step_id,
                         "observation_index": sample.clean_record.observation.step_index,
                         "clean_observation_sha256": canonical_hash(sample.clean_record.observation)}
                        for sample in transition.source_observations
                    ], "observation_index": transition.clean_record.observation.step_index}
                       if transition.source_observations else {}),
                }
                for transition in self.batch.transitions
            ],
        }
        if self.batch.rejection is not None:
            result["rejection"] = self.batch.rejection.to_dict()
        return result


@dataclass(frozen=True)
class EpisodeResult:
    outcome: str
    observation_count: int
    query_count: int
    action_count: int
    reset: ResetReceipt | None
    delivery: DeliveryFinalization | None
    inputs: tuple[InputReceipt, ...]
    commits: tuple[PolicyExecution, ...]
    native_step_ids: tuple[int, ...]
    failure: Failure | None
    cleanup_errors: tuple[str, ...]
    cleanup_completed: bool = True
    forward_inputs: tuple[ForwardInput, ...] = ()
    retain_observations: bool = False
    task_checks: tuple[TaskCheck, ...] = ()
    backend_id: str | None = None
    success_predicate_id: str | None = None
    backend_executions: tuple[BackendExecutionReceipt, ...] = ()
    native_calls: tuple[NativeCall, ...] = ()
    rest_references: RestReferenceBundle | None = None
    terminal_evidence: dict | None = None

    @property
    def delivery_valid(self) -> bool:
        return self.delivery is not None and (
            self.delivery.validation is None or self.delivery.validation.passed
        )

    @property
    def cleanup_confirmed(self) -> bool:
        return self.cleanup_completed and not self.cleanup_errors

    def to_dict(self) -> dict[str, object]:
        """Portable execution receipt; no neural-model/tensor-level claim."""
        final = self.delivery
        document: dict[str, object] = {
            "schema": "robotactile.episode.v1",
            "execution_contract": "one-observation-per-action-v1",
            "outcome": self.outcome,
            "observation_count": self.observation_count,
            "query_count": self.query_count,
            "action_count": self.action_count,
            "native_step_ids": list(self.native_step_ids),
            "reset_receipt_sha256": self.reset.sha256 if self.reset else None,
            "backend_evidence": {
                "schema": "robotactile.backend-evidence.v2"
                if any(
                    call.batch.rejection is not None for call in self.backend_executions
                )
                else "robotactile.backend-evidence.v1",
                "scope": "returned_execution_batches",
                "backend_id": self.backend_id,
                "success_predicate_id": self.success_predicate_id,
                "executions": [call.to_dict() for call in self.backend_executions],
            },
            "delivery_valid": self.delivery_valid,
            "manifest_sha256": final.manifest_sha256 if final else None,
            "clean_trace_sha256": final.clean_trace_sha256 if final else None,
            "delivered_trace_sha256": final.delivered_trace_sha256 if final else None,
            "validation_failure_codes": list(final.validation.failure_codes)
            if final and final.validation
            else [],
            "input_receipt_level": "policy_boundary",
            "input_receipt_sha256": canonical_hash(self.inputs),
            "forward_input_evidence": {
                "schema": "robotactile.forward-input-evidence.v1",
                "scope": "selected_forward_arguments",
                "events": [asdict(event) for event in self.forward_inputs],
                "causal_use_verified": False,
            },
            "inputs": [
                {
                    "query_index": index,
                    "observation_index": receipt.observation_index,
                    "clean_observation_sha256": receipt.clean_observation_sha256,
                    "delivered_observation_sha256": receipt.delivered_observation_sha256,
                }
                for index, receipt in enumerate(self.inputs)
            ],
            "commits": [
                {
                    "query_index": index,
                    "action_plan_sha256": execution.action_plan_sha256,
                    "executed_actions": execution.executed_actions.tolist(),
                    "observation_indices": [
                        o.step_index for o in execution.delivered_observations
                    ],
                    "observation_sha256": [
                        canonical_hash(o) for o in execution.delivered_observations
                    ],
                    "terminal_signal": execution.terminal_signal.value,
                }
                for index, execution in enumerate(self.commits)
            ],
            "failure": None
            if self.failure is None
            else {
                "code": self.failure.code,
                "kind": self.failure.kind.value,
                "message": self.failure.message,
                "details": list(self.failure.details),
            },
            "cleanup_confirmed": self.cleanup_confirmed,
            "cleanup_completed": self.cleanup_completed,
            "cleanup_errors": list(self.cleanup_errors),
        }
        sampling = self.reset.diagnostics.get("source_sampling") if self.reset else None
        if sampling is not None:
            document["execution_contract"] = "independent-source-observations-v1"
            document["source_sampling"] = thaw_value(sampling)
        if self.terminal_evidence is not None:
            document["terminal_evidence"] = self.terminal_evidence
        if self.task_checks:
            document["task_check_evidence"] = {
                "schema": "robotactile.task-check-evidence.v1",
                "scope": "observed_native_predicate_calls",
                "events": [asdict(event) for event in self.task_checks],
                "full_physical_trajectory_rejudged": False,
            }
        if self.native_calls:
            document["native_call_evidence"] = {
                "schema": "robotactile.native-call-evidence.v1",
                "scope": "observed_backend_and_nested_calls",
                "events": [asdict(event) for event in self.native_calls],
            }
        if self.retain_observations and final is not None:
            document["observation_evidence"] = {
                "schema": "robotactile.observation-evidence.v1",
                "scope": "complete_model_visible_delivery",
                "clean": [
                    observation_to_dict(record.observation)
                    for record in final.clean_records
                ],
                "delivered": [
                    observation_to_dict(record.observation)
                    for record in final.delivered_records
                ],
                "evaluation": {
                    "schema": "robotactile.delivery-evidence.v1",
                    "clean": [
                        evaluation_metadata_to_dict(r) for r in final.clean_records
                    ],
                    "delivered": [
                        evaluation_metadata_to_dict(r) for r in final.delivered_records
                    ],
                    "rest_references": rest_reference_to_dict(self.rest_references),
                },
            }
            if sampling is not None:
                document["observation_evidence"]["scope"] = "complete_source_delivery_with_policy_boundary_receipts"
        if final and final.dynamic_trace:
            document["dynamic_evidence"] = final.dynamic_evidence()
        return document


def run_episode(
    *,
    context: PolicyEpisodeContext,
    limits: EpisodeLimits,
    backend_factory: Callable[[ResourceScope], SimulationBackend],
    policy_factory: Callable[[ResourceScope], ClosedLoopPolicy],
    fault: FaultManifest | None = None,
    rest_references: RestReferenceBundle | None = None,
    fault_session: FaultSession | None = None,
    retain_observations: bool = False,
    reset_validator: Callable[[ResetReceipt], None] | None = None,
    progress: Callable[[str], None] | None = None,
    checkpoint: Callable[[EpisodeResult], None] | None = None,
) -> EpisodeResult:
    """Run one episode, owning resources before either factory starts.

    Factories register partial acquisitions with ``scope.own(resource)``. Returned
    backends/policies are also registered, deduplicated by object identity. This
    local loop cannot interrupt a blocked C/CUDA call; it is not live-qualified.
    ``retain_observations`` stores the completed model-visible clean/delivered
    arrays, evaluator provenance and supplied rest bundle for offline validation.
    Capture itself does not establish neural consumption or operator correctness.
    An optional reset validator applies the selected initial-state contract after
    retaining the returned reset receipt; it must not advance the backend.
    """
    if type(retain_observations) is not bool:
        raise TypeError("retain_observations must be a bool")
    if reset_validator is not None and not callable(reset_validator):
        raise TypeError("reset_validator must be callable or None")
    scope = ResourceScope()
    policy: ClosedLoopPolicy | None = None
    session: InferenceSession | None = None
    reset: ResetReceipt | None = None
    final: DeliveryFinalization | None = None
    failure: Failure | None = None
    outcome = "crash"
    action_count = observation_count = query_count = 0
    commits: list[PolicyExecution] = []
    native_steps: list[int] = []
    task_checks: list[TaskCheck] = []
    native_calls: list[NativeCall] = []
    backend_id = success_predicate_id = None
    backend_executions: list[BackendExecutionReceipt] = []
    terminal_evidence = None

    def snapshot(cleanup_completed: bool) -> EpisodeResult:
        return EpisodeResult(
            outcome,
            observation_count,
            query_count,
            action_count,
            reset,
            final,
            session.receipts if session else (),
            tuple(commits),
            tuple(native_steps),
            failure,
            scope.cleanup_errors,
            cleanup_completed,
            session.forward_inputs if session else (),
            retain_observations,
            tuple(task_checks),
            backend_id,
            success_predicate_id,
            tuple(backend_executions),
            tuple(native_calls),
            rest_references if retain_observations else None,
            terminal_evidence,
        )

    def notify(stage: str) -> None:
        if progress is not None:
            progress(stage)

    def deliver(record: EvaluationRecord) -> EvaluationRecord:
        nonlocal observation_count
        obs = record.observation
        if (obs.episode_id, obs.task, obs.seed) != (
            context.episode_id,
            context.task,
            context.initial_seed,
        ):
            raise EpisodeError("observation_identity_mismatch")
        assert session is not None
        delivered = session.deliver(record)
        observation_count += 1
        return delivered

    try:
        notify("initializing_backend")
        backend = scope.own(backend_factory(scope))
        # Metadata availability is not a new startup gate. Scientific validators
        # must require their selected identities, never infer them from a model.
        backend_id = getattr(backend, "backend_id", None)
        if type(backend_id) is not str or not backend_id.strip():
            backend_id = None
        success_predicate_id = getattr(backend, "success_predicate_id", None)
        if type(success_predicate_id) is not str or not success_predicate_id.strip():
            success_predicate_id = None
        notify("initializing_policy")
        policy = scope.own(policy_factory(scope))
        if backend.action_spec != context.action_spec:
            raise EpisodeError("backend_action_spec_mismatch")
        session = scope.own(
            InferenceSession(
                policy,
                fault=fault,
                rest_references=rest_references,
                fault_session=fault_session,
                owns_policy=False,
            )
        )
        notify("resetting_episode")
        with backend_evidence_scope(
            TaskCheckContext(context.episode_id, "reset", None, 0)
        ) as evidence:
            try:
                returned_reset = capture_native_call(
                    "robotactile.backend.reset.v1",
                    lambda: {},
                    lambda: backend.reset(context),
                    lambda value: {"native_reset_id": value.native_reset_id},
                )
            finally:
                task_checks.extend(evidence.events)
                native_calls.extend(evidence.calls)
        if not isinstance(returned_reset, ResetReceipt):
            raise EpisodeError("invalid_reset_receipt")
        reset = returned_reset
        if (reset.episode_id, reset.initial_seed, reset.exogenous_seed) != (
            context.episode_id,
            context.initial_seed,
            context.exogenous_seed,
        ):
            raise EpisodeError("reset_identity_mismatch")
        previous_native = reset.diagnostics.get("native_step_id")
        if type(previous_native) is not int or previous_native < 0:
            raise EpisodeError("missing_reset_native_step")
        sampling = reset.diagnostics.get("source_sampling")
        source_factor = 1
        if sampling is not None:
            expected = {
                "profile": "independent_tactile_60hz_action10hz_v1",
                "source_hz": 60, "action_hz": 10, "sim_hz": 120,
                "physics_steps_per_source": 2, "source_samples_per_action": 6,
            }
            if dict(sampling) != expected:
                raise EpisodeError("unsupported_source_sampling_profile")
            source_factor = 6
        if reset_validator is not None:
            reset_validator(reset)
        session.reset(context)
        started_at = time.monotonic()

        def wall_expired(stage: str) -> bool:
            nonlocal terminal_evidence
            if limits.scoring_wall_timeout_s is None:
                return False
            elapsed = time.monotonic() - started_at
            if elapsed < limits.scoring_wall_timeout_s:
                return False
            terminal_evidence = {
                "kind": "scoring_wall_timeout",
                "stage": stage,
                "elapsed_s": elapsed,
                "query_count": query_count,
                "action_count": action_count,
            }
            return True

        current = deliver(backend.observe())
        notify("episode_reset")
        outcome = "timeout"
        while action_count < limits.max_actions and query_count < limits.max_queries:
            if wall_expired("before_infer"):
                break
            query_count += 1
            plan = session.infer_delivered(current)
            if wall_expired("after_infer"):
                break
            if not isinstance(plan, ActionPlan):
                raise EpisodeError("invalid_action_plan")
            if plan.action_spec != context.action_spec:
                raise EpisodeError("policy_action_spec_mismatch")
            if plan.source_step_index != current.observation.step_index:
                raise EpisodeError("stale_action_plan")
            requested = plan.actions[: limits.max_actions - action_count]
            with backend_evidence_scope(
                TaskCheckContext(
                    context.episode_id, "execute", query_count - 1, action_count
                )
            ) as evidence:
                try:
                    batch = capture_native_call(
                        "robotactile.backend.execute.v1",
                        lambda requested=requested: {
                            "requested_action_count": len(requested)
                        },
                        lambda requested=requested: backend.execute(requested),
                        lambda value: {
                            "executed_action_count": value.executed_action_count
                        },
                    )
                except Exception as exc:
                    if not isinstance(exc, ActionBoundsRejected):
                        raise
                    if not np.array_equal(requested, exc.actions):
                        raise EpisodeError("rejected_action_mismatch") from exc
                    if limits.action_rejection_policy == "task_failure_v1":
                        batch = ExecutionBatch(
                            (),
                            0,
                            ExecutionRejection(
                                RejectionReason.ACTION_BOUNDS,
                                previous_native,
                                exc.diagnostics,
                            ),
                        )
                    elif limits.invalid_action_policy == "crash_v1":
                        raise
                    else:
                        # Read/write compatibility for already-frozen legacy policies.
                        terminal_evidence = {
                            "kind": "policy_invalid_action",
                            "policy": limits.invalid_action_policy,
                            "query_index": query_count - 1,
                            "action_offset": action_count,
                            "action_spec": plan.action_spec,
                            "source_step_index": plan.source_step_index,
                            "action_plan_sha256": plan.sha256,
                            "proposed_actions": plan.actions.tolist(),
                            "requested_actions": exc.actions.tolist(),
                            "lower_bounds": exc.lower.tolist(),
                            "upper_bounds": exc.upper.tolist(),
                            "executed": False,
                            "violating_coordinates": np.argwhere(
                                (exc.actions < exc.lower) | (exc.actions > exc.upper)
                            ).tolist(),
                        }
                        policy.abort("policy_invalid_action")
                        outcome = "policy_invalid_action"
                        break
                finally:
                    task_checks.extend(evidence.events)
                    native_calls.extend(evidence.calls)
            if not isinstance(batch, ExecutionBatch):
                raise EpisodeError("invalid_execution_batch")
            if (
                batch.rejection is not None
                and limits.action_rejection_policy == "strict_v1"
            ):
                raise batch.rejection.strict_error()
            backend_executions.append(
                BackendExecutionReceipt(
                    query_count - 1, action_count, len(requested), batch
                )
            )
            if batch.executed_action_count > len(requested):
                raise EpisodeError("executed_more_than_requested")
            if len(batch.transitions) != batch.executed_action_count:
                raise EpisodeError("unsupported_observation_action_cadence")
            if batch.rejection is not None and batch.executed_action_count >= len(
                requested
            ):
                raise EpisodeError("rejection_without_unexecuted_action")
            if batch.rejection is not None:
                batch.rejection.validate_prefix(
                    requested,
                    batch.executed_action_count,
                    batch.transitions[-1].native_step_id
                    if batch.transitions
                    else previous_native,
                )
            observations = []
            signal = BackendSignal.RUNNING
            for transition in batch.transitions:
                if signal is not BackendSignal.RUNNING:
                    raise EpisodeError("transition_after_terminal")
                if len(transition.source_observations) != source_factor - 1:
                    raise EpisodeError("source_sampling_count_mismatch")
                for sample in transition.source_observations:
                    if (
                        sample.native_step_id != previous_native + 2
                        or sample.clean_record.observation.step_index != observation_count
                    ):
                        raise EpisodeError("source_sampling_continuity_mismatch")
                    deliver(sample.clean_record)
                    previous_native = sample.native_step_id
                if transition.native_step_id <= previous_native:
                    raise EpisodeError("native_step_not_advanced")
                if source_factor > 1 and (
                    transition.native_step_id != previous_native + 2
                    or transition.clean_record.observation.step_index != observation_count
                ):
                    raise EpisodeError("source_sampling_boundary_mismatch")
                previous_native = transition.native_step_id
                current = deliver(transition.clean_record)
                observations.append(current.observation)
                native_steps.append(previous_native)
                signal = transition.signal
            action_count += batch.executed_action_count
            if batch.rejection is not None:
                rejection = batch.rejection
                if rejection.native_step_id != previous_native:
                    raise EpisodeError("rejection_native_step_changed")
                outcome = (
                    "policy_invalid_action"
                    if rejection.reason is RejectionReason.ACTION_BOUNDS
                    else "task_failure"
                )
                terminal_evidence = {
                    "kind": "action_rejection",
                    "policy": limits.action_rejection_policy,
                    "stage": "before_commit" if observations else "after_infer",
                    "query_index": query_count - 1,
                    "action_offset": action_count - batch.executed_action_count,
                    "action_spec": plan.action_spec,
                    "source_step_index": plan.source_step_index,
                    "action_plan_sha256": plan.sha256,
                    "proposed_actions": plan.actions.tolist(),
                    "requested_actions": requested.tolist(),
                    "executed_action_count": batch.executed_action_count,
                    "rejection": rejection.to_dict(),
                }
                if not observations:
                    policy.abort(outcome)
                    break
                signal = BackendSignal.TASK_FAILURE
            # The final (possibly clipped) chunk must be committed as terminal.
            # Stateful policies must not submit grounding for another inference
            # after the frozen action/query budget has already been exhausted.
            if signal is BackendSignal.RUNNING and (
                action_count >= limits.max_actions
                or query_count >= limits.max_queries
                or wall_expired("before_commit")
            ):
                signal = BackendSignal.TIMEOUT
            execution = PolicyExecution(
                plan.sha256,
                requested[: batch.executed_action_count],
                tuple(observations),
                signal,
            )
            commits.append(execution)
            session.commit(execution)
            notify("actions_committed")
            if signal is not BackendSignal.RUNNING:
                if batch.rejection is None:
                    outcome = signal.value
                break
        final = session.finalize()
        if final.validation is not None and not final.validation.passed:
            failure = Failure("delivery_validation_failed", FailureKind.PROTOCOL)
        notify("episode_finalized")
    except Exception as exc:
        outcome = "crash"
        failure = execution_failure(
            exc,
            code=exc.code
            if isinstance(exc, (EpisodeError, BackendBoundaryError))
            else "episode_execution_error",
            details=(json.dumps(thaw_value(exc.diagnostics), sort_keys=True),)
            if isinstance(exc, BackendBoundaryError) and exc.diagnostics
            else (),
        )
        if policy is not None:
            try:
                policy.abort(failure.code)
            except Exception as abort_error:
                failure = Failure(
                    failure.code,
                    failure.kind,
                    failure.message,
                    failure.details + (f"abort: {abort_error}",),
                )
    except BaseException:
        if policy is not None:
            with suppress(Exception):
                policy.abort("episode_cancelled")
        raise
    finally:
        # Persist completed execution facts BEFORE a native close can block.
        # Pending cleanup is explicit; this never authorizes GPU reuse.
        try:
            if checkpoint is not None:
                checkpoint(snapshot(False))
        finally:
            try:
                notify("resource_close_started")
            finally:
                scope.close()
            notify("resource_close_finished")
    return snapshot(True)
