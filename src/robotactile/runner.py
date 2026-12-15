"""Model-independent group lifecycle with fail-fast and cooperative close.

Integrations assemble lazy components. The runner alone invokes the public
episode engine, records conditions and handles group lifecycle.
This CPU/local compatibility path cannot interrupt a native hang. Supervised GPU
attempts use the separate node boundary and typed ledger reconciliation; they
cannot finish through this runner's cooperative boolean cleanup path.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from robotactile.artifacts import write_json
from robotactile.engine import EpisodeLimits, EpisodeSpec
from robotactile.evaluation import execute_condition, validate_condition_receipt
from robotactile.ledger import Ledger
from robotactile.protocol import FrozenProtocol
from robotactile.results import (
    ConditionResult,
    ExecutionBinding,
    Failure,
    FailureKind,
    RuntimeFailure,
    execution_failure,
)
from robotactile.retry import RetryPolicy


class GroupRuntime(Protocol):
    def prepare_condition(self, condition: str) -> EpisodeSpec:
        """Assemble fresh lazy factories; no acquisition, execution or scoring."""
        ...

    def close(self) -> None:
        """Release ALL resources owned by this attempt; raise if unconfirmed."""
        ...


RuntimeFactory = Callable[[FrozenProtocol, ExecutionBinding], GroupRuntime]


@dataclass(frozen=True)
class GroupRun:
    state: str
    results: tuple[ConditionResult, ...]
    failure: Failure | None = None
    acceptance_errors: tuple[str, ...] = ()


@dataclass(frozen=True)
class GroupExecution:
    results: tuple[ConditionResult, ...]
    failure: Failure | None
    cleanup_confirmed: bool
    interrupted: BaseException | None = None


Checkpoint = Callable[[tuple[ConditionResult, ...], Failure | None, str], None]


def run_group(
    ledger: Ledger,
    binding: ExecutionBinding,
    factory: RuntimeFactory,
    retry: RetryPolicy | None = None,
) -> GroupRun:
    """The factory must clean up its own partially constructed resources on error."""
    if ledger.protocol.document["evidence_tier"] != "synthetic":
        raise ValueError("in-process receipt acceptance is synthetic-only")
    ledger.claim(binding)
    retry = retry if retry is not None else RetryPolicy()
    execution = execute_group(
        ledger.protocol,
        binding,
        factory,
        progress=lambda condition, stage: ledger.record_progress(
            binding, condition, stage
        ),
    )
    if execution.failure is not None:
        state = ledger.fail(
            binding,
            execution.failure,
            retry,
            cleanup_confirmed=execution.cleanup_confirmed,
            results=execution.results,
        )
        if execution.interrupted is not None:
            raise execution.interrupted
        return GroupRun(state, execution.results, execution.failure)
    errors = ledger.complete(
        binding, execution.results, cleanup_confirmed=execution.cleanup_confirmed
    )
    return GroupRun(
        "blocked" if errors else "accepted", execution.results, acceptance_errors=errors
    )


def condition_path(output: Path, condition: str) -> Path:
    """A condition is an identifier, never an arbitrary output path."""
    if (
        not condition
        or condition in {".", ".."}
        or any(
            c not in "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_.-"
            for c in condition
        )
    ):
        raise ValueError("condition must be a portable filename component")
    return output / f"{condition}.json"


def _check_spec(
    protocol: FrozenProtocol,
    binding: ExecutionBinding,
    condition: str,
    spec: EpisodeSpec,
) -> None:
    if type(spec) is not EpisodeSpec:
        raise TypeError("integration must return EpisodeSpec, not a result")
    if (spec.context.task, spec.context.initial_seed) != (
        binding.key.task,
        binding.key.seed,
    ):
        raise ValueError("episode context does not match the group")
    semantics = protocol.document["semantics"]
    if "noise_validation" in semantics and not spec.retain_observations:
        raise ValueError("noise validation requires explicit retain_observations=True")
    if spec.fault_session is not None:
        raise ValueError(
            "frozen groups require explicit manifests, not custom sessions"
        )
    if (
        spec.limits != EpisodeLimits.from_semantics(semantics)
        or (spec.fault.to_dict() if spec.fault else None)
        != semantics["manifests"][condition]
    ):
        raise ValueError("episode limits or fault differ from the frozen protocol")
    expected_rest = semantics.get("rest_reference_sha256")
    if expected_rest is not None and (
        spec.rest_references is None or spec.rest_references.sha256 != expected_rest
    ):
        raise ValueError("episode rest reference differs from the frozen protocol")


def execute_group(
    protocol: FrozenProtocol,
    binding: ExecutionBinding,
    factory: RuntimeFactory,
    *,
    progress: Callable[[str, str], None],
    checkpoint: Checkpoint | None = None,
) -> GroupExecution:
    """Shared condition execution, with no ledger access or acceptance decision.

    Checkpoint before close preserves completed evidence even if close hangs.
    These candidate records are worker claims, not independently validated results.
    The external supervisor, not this function, bounds blocked native calls.
    """
    if binding.key not in protocol.group_keys():
        raise ValueError("execution is outside the frozen protocol")
    runtime: GroupRuntime | None = None
    failure: Failure | None = None
    interrupted: BaseException | None = None
    results: list[ConditionResult] = []
    cleanup_confirmed = True
    order = protocol.condition_order(binding.key.seed)
    condition = order[0]
    try:
        if checkpoint:
            checkpoint((), None, "constructing")
        runtime = factory(protocol, binding)
        output = Path(binding.output_uri)
        if not output.is_absolute():
            raise ValueError("local group execution requires an absolute output path")
        for condition in order:
            condition_path(output, condition)
        output.mkdir(parents=True, exist_ok=False)
        for condition in order:

            def condition_progress(stage: str, current: str = condition) -> None:
                progress(current, stage)

            condition_progress("condition_started")
            identity = {
                "schema": "robotactile.condition.v1",
                "evidence_tier": protocol.document["evidence_tier"],
                "protocol_sha256": protocol.sha256,
                "binding_sha256": binding.sha256,
                "condition": condition,
            }
            rule = protocol.document["conditions"][condition]
            if binding.key.model in rule["unsupported_models"]:
                document = {
                    **identity,
                    "unsupported_code": "protocol_declared_unsupported",
                }
                write_json(condition_path(output, condition), document)
            else:
                spec = runtime.prepare_condition(condition)
                _check_spec(protocol, binding, condition, spec)
                # If acquisition/recording raises, cleanup is unknown until a
                # complete engine receipt or the external guardian proves it.
                cleanup_confirmed = False
                document = execute_condition(
                    spec,
                    condition_path(output, condition),
                    identity=identity,
                    progress=condition_progress,
                )
                cleanup_confirmed = document["episode"]["cleanup_confirmed"]
            result = validate_condition_receipt(protocol, binding, condition, document)
            results.append(result)
            condition_progress("condition_terminal")
            if checkpoint:
                checkpoint(tuple(results), None, "condition_terminal")
            # No model-name branch. A crashed condition can never be repaired by
            # continuing other conditions in the same group or another attempt.
            if result.execution == "crashed" or result.outcome == "crash":
                recorded = document["episode"].get("failure")
                cause = (
                    Failure.from_dict(recorded)
                    if recorded is not None
                    else Failure("condition_crashed", FailureKind.DETERMINISTIC)
                )
                raise RuntimeFailure(
                    Failure(
                        cause.code,
                        cause.kind,
                        cause.message,
                        details=(*cause.details, f"condition={condition}"),
                    )
                )
            if not cleanup_confirmed:
                raise RuntimeFailure(
                    Failure(
                        "cleanup_unconfirmed",
                        FailureKind.CLEANUP,
                        details=tuple(document["episode"]["cleanup_errors"]),
                    )
                )
    except RuntimeFailure as exc:
        failure = exc.failure
    except Exception as exc:
        failure = execution_failure(exc, code="unhandled_execution_error")
    except (KeyboardInterrupt, SystemExit) as exc:
        failure = Failure("execution_interrupted", FailureKind.DETERMINISTIC)
        interrupted = exc
    finally:
        # Do not let a candidate-write error skip cooperative cleanup. It is an
        # infrastructure/evidence failure, not a successful scientific terminal.
        if checkpoint:
            try:
                checkpoint(tuple(results), failure, "conditions_finished")
            except Exception as exc:
                failure = failure or (
                    execution_failure(exc, code="candidate_write_failed")
                    if isinstance(exc, OSError)
                    else Failure(
                        "candidate_write_failed", FailureKind.PROTOCOL, str(exc)
                    )
                )
        if runtime is not None:
            try:
                try:
                    progress(condition, "resource_close_started")
                finally:
                    runtime.close()
                progress(condition, "resource_close_finished")
            except Exception as exc:
                cleanup_confirmed = False
                cleanup_note = f"cleanup: {type(exc).__name__}: {exc}"
                failure = (
                    Failure(
                        failure.code,
                        failure.kind,
                        failure.message,
                        failure.details + (cleanup_note,),
                    )
                    if failure
                    else Failure(
                        "cleanup_unconfirmed", FailureKind.CLEANUP, cleanup_note
                    )
                )
    if checkpoint:
        checkpoint(tuple(results), failure, "closed")
    return GroupExecution(tuple(results), failure, cleanup_confirmed, interrupted)
