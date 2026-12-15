"""Shared recording and offline receipt validation, not a scientific scorer.

No model code runs during validation. Receipts check structural consistency at
the policy boundary; a new protocol can explicitly require independent retained
noise validation too. Neither establishes encoder consumption.
Execution eligibility and resource cleanup remain distinct.
"""

from __future__ import annotations

import json
import math
from collections.abc import Callable
from dataclasses import asdict
from pathlib import Path

import numpy as np

from robotactile import engine
from robotactile.artifacts import write_json
from robotactile.engine import EpisodeLimits, EpisodeResult, EpisodeSpec
from robotactile.kernel.contracts import canonical_json
from robotactile.kernel.manifests import FaultManifest
from robotactile.model_support.closed_loop.contracts import ActionPlan
from robotactile.model_support.execution.contracts import (
    ActionBoundsRejected,
    ExecutionRejection,
    RejectionReason,
)
from robotactile.protocol import (
    MODEL_TERMINALS,
    NOISE_VALIDATION_PROFILE,
    TASK_VALIDATION_PROFILE,
    FrozenProtocol,
    content_hash,
    require_sha256,
)
from robotactile.results import ConditionResult, ExecutionBinding, Failure


INDEPENDENT_SOURCE_SAMPLING = {
    "profile": "independent_tactile_60hz_action10hz_v1",
    "source_hz": 60,
    "action_hz": 10,
    "sim_hz": 120,
    "physics_steps_per_source": 2,
    "source_samples_per_action": 6,
}


def source_sampling_factor(episode: dict, reset: dict | None = None) -> int:
    """Validate the versioned source contract without weakening legacy cadence."""
    sampling = episode.get("source_sampling")
    if episode.get("execution_contract") == "independent-source-observations-v1":
        if (
            type(sampling) is not dict
            or canonical_json(sampling) != canonical_json(INDEPENDENT_SOURCE_SAMPLING)
            or (reset is not None and canonical_json(
                reset["diagnostics"].get("source_sampling")
            ) != canonical_json(sampling))
        ):
            raise ValueError("independent source sampling profile mismatch")
        return 6
    if (
        episode.get("execution_contract") != "one-observation-per-action-v1"
        or "source_sampling" in episode
        or (reset is not None and "source_sampling" in reset["diagnostics"])
    ):
        raise ValueError("unsupported execution or source sampling contract")
    return 1


def pre_reset_failure(episode: dict, reset: dict | None) -> Failure | None:
    """Read an engine crash that happened before any reset receipt or rollout."""
    failure = episode.get("failure")
    if not (
        reset is None
        and episode.get("schema") == "robotactile.episode.v1"
        and episode.get("outcome") == "crash"
        and type(failure) is dict
        and isinstance(failure.get("code"), str)
        and episode["delivery_valid"] is False
        and episode["reset_receipt_sha256"] is None
        and episode["execution_contract"] == "one-observation-per-action-v1"
        and all(
            type(episode.get(name)) is int and episode[name] == 0
            for name in ("action_count", "observation_count", "query_count")
        )
        and all(episode.get(name) == [] for name in ("inputs", "commits", "native_step_ids"))
        and not any(
            name in episode
            for name in ("source_sampling", "terminal_evidence", "observation_evidence")
        )
    ):
        return None
    return Failure.from_dict(failure)


def execute_condition(
    spec: EpisodeSpec,
    path: Path,
    *,
    identity: dict,
    progress: Callable[[str], None],
) -> dict:
    """One component-to-engine-to-artifact path, with pre-close preservation."""
    if type(spec) is not EpisodeSpec:
        raise TypeError("integration must return EpisodeSpec, not an execution result")
    if set(identity) & {"context", "limits", "reset", "episode", "phase"}:
        raise ValueError("identity cannot override episode facts")
    if path.exists() or path.is_symlink():
        raise FileExistsError(path)
    persisted = False

    def record(result: EpisodeResult) -> dict:
        nonlocal persisted
        document = {
            **identity,
            "phase": "closed" if result.cleanup_completed else "episode_finished",
            "context": asdict(spec.context),
            "limits": spec.limits.to_dict(),
            "reset": None
            if result.reset is None
            else json.loads(canonical_json(result.reset)),
            "episode": result.to_dict(),
        }
        write_json(path, document, replace=persisted)
        persisted = True
        return document

    episode = engine.run_episode(**vars(spec), progress=progress, checkpoint=record)
    return record(episode)


def validate_episode_receipt(
    document: dict,
    *,
    require_clean: bool = False,
    require_cleanup: bool = True,
) -> dict:
    """Check recorded execution, not the truth of a task-success predicate."""
    episode = document["episode"]
    factor = source_sampling_factor(episode, document["reset"])
    if (
        episode.get("schema") != "robotactile.episode.v1"
        or episode.get("failure") is not None
        or episode.get("delivery_valid") is not True
        or episode.get("input_receipt_level") != "policy_boundary"
        or episode.get("outcome") not in MODEL_TERMINALS
        or episode.get("validation_failure_codes") != []
    ):
        raise ValueError("episode is not a complete valid execution")
    if require_cleanup and (
        episode.get("cleanup_confirmed") is not True
        or episode.get("cleanup_errors") != []
    ):
        raise ValueError("episode cleanup is unconfirmed")
    if require_clean and episode.get("manifest_sha256") is not None:
        raise ValueError("Clean execution names a fault manifest")
    for name in ("action_count", "observation_count", "query_count"):
        if type(episode.get(name)) is not int or episode[name] < 0:
            raise ValueError(f"invalid {name}")
    actions, queries = episode["action_count"], episode["query_count"]
    limits = EpisodeLimits(**document["limits"])
    uncommitted = _validate_terminal_evidence(
        episode, limits, document["reset"]["diagnostics"].get("native_step_id")
    )
    if not episode.get("terminal_evidence") and (actions < 1 or queries < 1):
        raise ValueError("empty execution without a terminal witness")
    if actions > limits.max_actions or queries > limits.max_queries:
        raise ValueError("episode exceeded its declared limits")
    reset = document["reset"]
    if content_hash(reset) != episode["reset_receipt_sha256"]:
        raise ValueError("reset receipt hash mismatch")
    context = document["context"]
    if (episode.get("terminal_evidence") or {}).get("kind") in {
        "policy_invalid_action",
        "action_rejection",
    } and episode["terminal_evidence"]["action_spec"] != context["action_spec"]:
        raise ValueError("rejected action spec differs from context")
    if any(
        reset[k] != context[k] for k in ("episode_id", "initial_seed", "exogenous_seed")
    ):
        raise ValueError("reset context mismatch")
    initial = reset["diagnostics"].get("native_step_id")
    steps = episode["native_step_ids"]
    if (
        type(initial) is not int
        or initial < 0
        or len(steps) != actions
        or any(type(v) is not int for v in steps)
        or any(b <= a for a, b in zip([initial, *steps][:-1], steps, strict=True))
        or episode["observation_count"] != actions * factor + 1
    ):
        raise ValueError("native progression or observation cadence mismatch")
    if factor != 1 and any(
        b - a != 12 for a, b in zip([initial, *steps][:-1], steps, strict=True)
    ):
        raise ValueError("independent source action cadence mismatch")
    inputs, commits = episode["inputs"], episode["commits"]
    if len(inputs) != queries or len(commits) != queries - uncommitted:
        raise ValueError("query/commit count mismatch")
    count = 0
    for index, (receipt, commit) in enumerate(
        zip(inputs[: len(commits)], commits, strict=True)
    ):
        if receipt["query_index"] != index or commit["query_index"] != index:
            raise ValueError("query identity mismatch")
        if receipt["observation_index"] != count * factor:
            raise ValueError("policy query does not follow preceding execution")
        clean = receipt["clean_observation_sha256"]
        require_sha256(clean)
        require_sha256(receipt["delivered_observation_sha256"])
        if require_clean and clean != receipt["delivered_observation_sha256"]:
            raise ValueError("Clean input was modified")
        require_sha256(commit["action_plan_sha256"])
        rows = commit["executed_actions"]
        if not rows or any(
            not isinstance(row, list)
            or len(row) != 8
            or any(type(v) not in (int, float) for v in row)
            for row in rows
        ):
            raise ValueError("invalid executed action shape")
        # canonical serialization rejects non-finite action values.
        content_hash(rows)
        indices = [i * factor for i in range(count + 1, count + len(rows) + 1)]
        if commit["observation_indices"] != indices or len(
            commit["observation_sha256"]
        ) != len(rows):
            raise ValueError("commit observation cadence mismatch")
        for digest in commit["observation_sha256"]:
            require_sha256(digest)
        if index < queries - 1 and commit["terminal_signal"] != "running":
            raise ValueError("execution continued after terminal")
        count += len(rows)
    if count != actions:
        raise ValueError("committed action total mismatch")
    if uncommitted:
        receipt = inputs[-1]
        if (
            receipt["query_index"] != queries - 1
            or receipt["observation_index"] != actions * factor
        ):
            raise ValueError("unexecuted query identity mismatch")
        require_sha256(receipt["clean_observation_sha256"])
        require_sha256(receipt["delivered_observation_sha256"])
        if (
            require_clean
            and receipt["clean_observation_sha256"]
            != receipt["delivered_observation_sha256"]
        ):
            raise ValueError("Clean unexecuted input was modified")
    terminal = commits[-1]["terminal_signal"] if commits else None
    # The engine commits budget exhaustion as TIMEOUT. A native terminal may
    # occur before a budget, but a final RUNNING commit is never completion.
    detached = bool(episode.get("terminal_evidence")) and (
        not commits or episode["terminal_evidence"].get("stage") != "before_commit"
    )
    if (not detached and terminal != episode["outcome"]) or (
        detached and commits and terminal != "running"
    ):
        raise ValueError("terminal signal and outcome mismatch")
    receipts = [
        {
            "observation_index": row["observation_index"],
            "clean_observation_sha256": row["clean_observation_sha256"],
            "delivered_observation_sha256": row["delivered_observation_sha256"],
            "evidence_level": "policy_boundary",
        }
        for row in inputs
    ]
    if content_hash(receipts) != episode["input_receipt_sha256"]:
        raise ValueError("input receipt hash mismatch")
    if (
        require_clean
        and episode["clean_trace_sha256"] != episode["delivered_trace_sha256"]
    ):
        raise ValueError("Clean trace was modified")
    for key in ("clean_trace_sha256", "delivered_trace_sha256", "input_receipt_sha256"):
        require_sha256(episode[key])
    if factor != 1 and "backend_evidence" not in episode:
        raise ValueError("independent source requires complete backend evidence")
    if "backend_evidence" in episode:
        _validate_backend_evidence(episode, limits, initial)
    return {
        "outcome": episode["outcome"],
        "action_count": actions,
        "query_count": queries,
        "observation_count": episode["observation_count"],
    }


def _validate_terminal_evidence(
    episode: dict, limits: EpisodeLimits, initial_native: int
) -> int:
    """Validate explicit unexecuted-query/budget facts, not world truth."""
    proof = episode.get("terminal_evidence")
    if proof is None:
        if episode["outcome"] == "policy_invalid_action":
            raise ValueError("missing action rejection evidence")
        return 0
    if not isinstance(proof, dict):
        raise ValueError("invalid terminal evidence")
    if proof.get("kind") == "action_rejection":
        return _validate_rejection_evidence(episode, limits, initial_native)
    if proof.get("kind") == "scoring_wall_timeout":
        elapsed = proof.get("elapsed_s")
        if (
            limits.scoring_wall_timeout_s is None
            or episode["outcome"] != "timeout"
            or type(elapsed) not in (int, float)
            or not math.isfinite(elapsed)
            or elapsed < limits.scoring_wall_timeout_s
            or proof.get("query_count") != episode["query_count"]
            or proof.get("action_count") != episode["action_count"]
            or proof.get("stage")
            not in {"before_infer", "after_infer", "before_commit"}
        ):
            raise ValueError("invalid scoring wall timeout evidence")
        if proof["stage"] != "before_infer" and episode["query_count"] < 1:
            raise ValueError("wall timeout stage requires an inference")
        if proof["stage"] == "before_commit" and episode["action_count"] < 1:
            raise ValueError("before-commit timeout requires returned actions")
        return int(proof["stage"] == "after_infer")
    if (
        proof.get("kind") != "policy_invalid_action"
        or limits.invalid_action_policy == "crash_v1"
    ):
        raise ValueError("unexpected terminal evidence")
    plan = ActionPlan(
        proof["action_spec"],
        proof["source_step_index"],
        np.asarray(proof["proposed_actions"], dtype=np.float32),
    )
    rejected = ActionBoundsRejected(
        np.asarray(proof["requested_actions"], dtype=np.float32),
        np.asarray(proof["lower_bounds"], dtype=np.float32),
        np.asarray(proof["upper_bounds"], dtype=np.float32),
    )
    if (
        episode["outcome"] != "policy_invalid_action"
        or proof.get("policy") != limits.invalid_action_policy
        or proof.get("executed") is not False
        or proof.get("query_index") != episode["query_count"] - 1
        or proof.get("action_offset") != episode["action_count"]
        or plan.source_step_index != episode["action_count"] * source_sampling_factor(episode)
        or plan.sha256 != proof["action_plan_sha256"]
        or not np.array_equal(
            plan.actions[: limits.max_actions - episode["action_count"]],
            rejected.actions,
        )
        or proof.get("violating_coordinates")
        != np.argwhere(
            (rejected.actions < rejected.lower) | (rejected.actions > rejected.upper)
        ).tolist()
    ):
        raise ValueError("action rejection evidence mismatch")
    return 1


def _validate_rejection_evidence(
    episode: dict, limits: EpisodeLimits, initial_native: int
) -> int:
    """Validate the common execution refusal, including its real prefix."""
    proof = episode["terminal_evidence"]
    if (
        limits.action_rejection_policy != "task_failure_v1"
        or proof.get("policy") != limits.action_rejection_policy
    ):
        raise ValueError("action rejection is not authorized by episode semantics")
    plan = ActionPlan(
        proof["action_spec"],
        proof["source_step_index"],
        np.asarray(proof["proposed_actions"], dtype=np.float32),
    )
    requested = np.asarray(proof["requested_actions"], dtype=np.float32)
    executed, offset = proof["executed_action_count"], proof["action_offset"]
    if (
        type(executed) is not int
        or type(offset) is not int
        or offset < 0
        or not 0 <= executed < len(requested)
        or offset + executed != episode["action_count"]
        or proof.get("query_index") != episode["query_count"] - 1
        or episode["query_count"] < 1
        or plan.source_step_index != offset * source_sampling_factor(episode)
        or plan.sha256 != proof["action_plan_sha256"]
        or not np.array_equal(requested, plan.actions[: limits.max_actions - offset])
        or proof.get("stage") != ("before_commit" if executed else "after_infer")
    ):
        raise ValueError("rejected action request or prefix mismatch")
    rejection = ExecutionRejection(**proof["rejection"])
    native = (
        episode["native_step_ids"][-1] if episode["native_step_ids"] else initial_native
    )
    rejection.validate_prefix(requested, executed, native)
    expected = (
        "policy_invalid_action"
        if rejection.reason is RejectionReason.ACTION_BOUNDS
        else "task_failure"
    )
    if episode["outcome"] != expected:
        raise ValueError("rejection reason and terminal outcome mismatch")
    if executed:
        commit = episode["commits"][-1]
        if (
            commit["action_plan_sha256"] != plan.sha256
            or commit["executed_actions"] != requested[:executed].tolist()
        ):
            raise ValueError(
                "rejected batch executed prefix differs from policy commit"
            )
    if (
        episode.get("backend_evidence", {}).get("schema")
        != "robotactile.backend-evidence.v2"
    ):
        raise ValueError("rejection requires versioned backend evidence")
    return int(executed == 0)


def _validate_backend_evidence(
    episode: dict, limits: EpisodeLimits, initial_native: int
) -> None:
    """Cross-check returned facts, not the physics or backend's predicates.

    Older receipts can omit this section; they do not gain backend evidence.
    Failed episodes retain partial returns for diagnosis, not acceptance.
    """
    evidence = episode["backend_evidence"]
    factor = source_sampling_factor(episode)
    if (
        evidence.get("schema")
        not in {"robotactile.backend-evidence.v1", "robotactile.backend-evidence.v2"}
        or evidence.get("scope") != "returned_execution_batches"
        or any(
            value is not None and (type(value) is not str or not value.strip())
            for value in (
                evidence.get("backend_id"),
                evidence.get("success_predicate_id"),
            )
        )
    ):
        raise ValueError("invalid backend evidence identity or schema")
    calls = evidence["executions"]
    refusal = (episode.get("terminal_evidence") or {}).get("kind") == "action_rejection"
    proof = episode.get("terminal_evidence", {})
    empty_refusal = refusal and proof["executed_action_count"] == 0
    if len(calls) != len(episode["commits"]) + int(empty_refusal):
        raise ValueError("backend execution count mismatch")
    if evidence["schema"] == "robotactile.backend-evidence.v2" and not refusal:
        raise ValueError("v2 backend evidence requires an explicit rejection witness")
    offset = 0
    for query, call in enumerate(calls):
        commit = episode["commits"][query] if query < len(episode["commits"]) else None
        rejected = refusal and query == len(calls) - 1
        if rejected:
            if call.get("rejection") != proof["rejection"]:
                raise ValueError("backend rejection differs from terminal witness")
            if call.get("executed_action_count") != proof["executed_action_count"]:
                raise ValueError("backend rejection prefix count mismatch")
            if call.get("requested_action_count") != len(proof["requested_actions"]):
                raise ValueError("backend rejection request count mismatch")
        elif "rejection" in call:
            raise ValueError("unexpected intermediate backend rejection")
        if any(
            type(call.get(name)) is not int
            for name in (
                "query_index",
                "action_offset",
                "requested_action_count",
                "executed_action_count",
            )
        ):
            raise ValueError("invalid backend execution counters")
        executed = call["executed_action_count"]
        requested = call["requested_action_count"]
        transitions = call["transitions"]
        if (
            call["query_index"] != query
            or call["action_offset"] != offset
            or not (0 if rejected else 1)
            <= executed
            <= requested
            <= limits.max_actions - offset
            or requested < 1
            or executed != (len(commit["executed_actions"]) if commit else 0)
            or len(transitions) != executed
        ):
            raise ValueError("backend query or action count mismatch")
        for index, row in enumerate(transitions):
            if (
                type(row.get("native_step_id")) is not int
                or row["native_step_id"] != episode["native_step_ids"][offset + index]
                or row.get("signal") not in {"running", *MODEL_TERMINALS}
                or (index < executed - 1 and row["signal"] != "running")
                or type(row.get("diagnostics")) is not dict
            ):
                raise ValueError("backend transition mismatch")
            content_hash(row["diagnostics"])
            if factor != 1:
                action_index = offset + index
                samples = row.get("source_observations")
                if (
                    type(samples) is not list or len(samples) != 5
                    or type(row.get("observation_index")) is not int
                    or row["observation_index"] != (action_index + 1) * factor
                ):
                    raise ValueError("independent source transition coverage mismatch")
                previous_native = (
                    episode["native_step_ids"][action_index - 1]
                    if action_index else initial_native
                )
                for subindex, sample in enumerate(samples, 1):
                    if (
                        type(sample) is not dict
                        or set(sample) != {"native_step_id", "observation_index",
                                           "clean_observation_sha256"}
                        or type(sample["native_step_id"]) is not int
                        or sample["native_step_id"] != previous_native + 2 * subindex
                        or type(sample["observation_index"]) is not int
                        or sample["observation_index"] != action_index * factor + subindex
                    ):
                        raise ValueError("independent source sample continuity mismatch")
                    require_sha256(sample["clean_observation_sha256"])
                if row["native_step_id"] != previous_native + 12:
                    raise ValueError("independent source final native boundary mismatch")
            elif "source_observations" in row:
                raise ValueError("legacy transition contains independent source samples")
        offset += executed
        if rejected:
            if any(row["signal"] != "running" for row in transitions):
                raise ValueError("rejection cannot follow a terminal transition")
            if commit and commit["terminal_signal"] != "task_failure":
                raise ValueError("rejected prefix must commit a terminal task failure")
            continue
        native_signal = transitions[-1]["signal"]
        expected = native_signal
        if native_signal == "running" and (
            offset >= limits.max_actions
            or query + 1 >= limits.max_queries
            or (
                query == len(calls) - 1
                and (episode.get("terminal_evidence") or {}).get("stage")
                == "before_commit"
            )
        ):
            expected = "timeout"
        if commit["terminal_signal"] != expected:
            raise ValueError("backend signal and committed terminal mismatch")


def validate_condition_receipt(
    protocol: FrozenProtocol,
    binding: ExecutionBinding,
    condition: str,
    document: dict,
) -> ConditionResult:
    """Bind facts to the original plan; never accept worker eligibility flags.

    An explicit frozen noise-validation profile additionally checks retained
    raw delivery. Neither check satisfies scientific exposure/tensor requirements.
    The controller separately requires externally confirmed resource cleanup.
    """
    frozen = protocol.document
    if (
        binding.key not in protocol.group_keys()
        or document.get("schema") != "robotactile.condition.v1"
        or document.get("evidence_tier") != frozen["evidence_tier"]
        or document.get("protocol_sha256") != protocol.sha256
        or document.get("binding_sha256") != binding.sha256
        or document.get("condition") != condition
        or condition not in frozen["conditions"]
    ):
        raise ValueError("foreign condition artifact")
    if binding.key.model in frozen["conditions"][condition]["unsupported_models"]:
        if document.get("unsupported_code") != "protocol_declared_unsupported" or any(
            k in document for k in ("episode", "context", "reset", "limits")
        ):
            raise ValueError("typed unsupported facts required")
        return ConditionResult(
            binding.sha256,
            condition,
            "unsupported",
            "unsupported",
            0,
            True,
            False,
            False,
            unsupported_code=document["unsupported_code"],
        )
    if "unsupported_code" in document:
        raise ValueError("unexpected unsupported condition")
    context, limits, episode = (
        document["context"],
        document["limits"],
        document["episode"],
    )
    if (context["task"], context["initial_seed"]) != (
        binding.key.task,
        binding.key.seed,
    ):
        raise ValueError("episode context does not match the group")
    semantics = frozen["semantics"]
    source_definition = semantics.get("source_sampling")
    if source_definition is not None:
        expected_sampling = canonical_json(source_definition)
        pre_reset_crash = (
            expected_sampling == canonical_json(INDEPENDENT_SOURCE_SAMPLING)
            and pre_reset_failure(episode, document["reset"]) is not None
        )
        if not pre_reset_crash and (
            source_sampling_factor(episode, document["reset"]) != 6
            or expected_sampling != canonical_json(episode["source_sampling"])
        ):
            raise ValueError("source sampling differs from frozen protocol")
    elif (
        episode.get("execution_contract") == "independent-source-observations-v1"
        or "source_sampling" in episode
        or "source_sampling" in (document.get("reset") or {}).get("diagnostics", {})
    ):
        raise ValueError("independent source sampling is not frozen in protocol")
    if EpisodeLimits(**limits) != EpisodeLimits.from_semantics(semantics):
        raise ValueError("episode limits differ from the frozen protocol")
    manifest = semantics["manifests"][condition]
    expected = FaultManifest.from_dict(manifest).sha256 if manifest else None
    if (
        episode["manifest_sha256"] is not None or episode["delivery_valid"] is True
    ) and episode["manifest_sha256"] != expected:
        raise ValueError("fault manifest changed")
    if document.get("phase") not in ("episode_finished", "closed"):
        raise ValueError("unknown condition phase")
    if episode.get("cleanup_completed") is not (document["phase"] == "closed"):
        raise ValueError("condition phase and cleanup receipt disagree")
    valid = (
        episode["delivery_valid"] is True
        and episode["failure"] is None
        and not episode["validation_failure_codes"]
    )
    if valid:
        if semantics.get("noise_validation") == NOISE_VALIDATION_PROFILE:
            # This entry point performs the same episode-receipt gate before
            # checking retained delivery. Do not traverse the receipt twice.
            # Import only here to keep low-level receipt parsing pure.
            from robotactile.noise_validation import validate_noise_evidence

            noise = validate_noise_evidence(
                document,
                manifest=FaultManifest.from_dict(manifest) if manifest else None,
                rest_reference_sha256=semantics.get("rest_reference_sha256"),
            )
            if not noise["delivery_valid"]:
                raise ValueError(
                    f"{condition}: independent noise validation failed: "
                    + ", ".join(noise["failure_codes"])
                )
        else:
            validate_episode_receipt(
                document,
                require_clean=condition == "Clean",
                require_cleanup=False,
            )
        if semantics.get("task_validation") == TASK_VALIDATION_PROFILE:
            from robotactile.task_outcomes import (
                LiftBottleOutcomeContract,
                recompute_lift_bottle_outcome,
            )

            task = recompute_lift_bottle_outcome(
                document, LiftBottleOutcomeContract(**semantics["outcome_contract"])
            )
            if (
                task["status"] != "matched"
                or not task["returned_execution_facts_verified"]
            ):
                raise ValueError(
                    f"{condition}: recorded task validation failed: "
                    + "; ".join(task.get("reasons", []))
                    + f" (status={task['status']}; returned execution facts required)"
                )
    return ConditionResult(
        binding.sha256,
        condition,
        "crashed" if episode["outcome"] == "crash" else "completed",
        episode["outcome"],
        episode["observation_count"],
        True,
        episode["delivery_valid"],
        valid,
        episode["input_receipt_sha256"],
        "not_required",
    )
