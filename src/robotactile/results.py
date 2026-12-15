"""Execution, model outcome, injection evidence and acceptance are separate axes."""

from __future__ import annotations

import errno
import math
import posixpath
from dataclasses import asdict, dataclass
from enum import Enum
from urllib.parse import unquote, urlsplit, urlunsplit

from robotactile.protocol import FrozenProtocol, GroupKey, content_hash, require_sha256


class FailureKind(str, Enum):
    TRANSIENT = "transient_infrastructure"
    DETERMINISTIC = "deterministic_execution"
    PROTOCOL = "protocol_evidence"
    CLEANUP = "cleanup_unconfirmed"


@dataclass(frozen=True)
class ExecutionOwner:
    """Exact node identity; its digest is an identifier, not authentication."""

    binding_sha256: str
    node_id: str
    boot_id: str
    gpu_uuid: str
    generation: int
    unit_name: str
    policy_sha256: str

    def __post_init__(self) -> None:
        for value in (self.binding_sha256, self.policy_sha256):
            require_sha256(value)
        for value in (self.node_id, self.boot_id, self.gpu_uuid, self.unit_name):
            if not isinstance(value, str) or not value.strip():
                raise ValueError("owner identity fields must be nonempty strings")
        if type(self.generation) is not int or self.generation < 1:
            raise ValueError("generation must be a positive integer")

    @property
    def sha256(self) -> str:
        return content_hash(asdict(self))

    @classmethod
    def from_dict(cls, raw: dict) -> ExecutionOwner:
        return cls(**raw)


@dataclass(frozen=True)
class CleanupReceipt:
    """Trusted controller observation; unknown probes never establish cleanup."""

    owner: ExecutionOwner
    observed_at: float
    launch_closed: bool
    unit_stopped: bool
    descendants_empty: bool
    gpu_clients_absent: bool | None
    gpu_healthy: bool | None
    probe_error: str = ""

    def __post_init__(self) -> None:
        if not isinstance(self.owner, ExecutionOwner):
            raise ValueError("typed execution owner required")
        if type(self.observed_at) not in (int, float) or not math.isfinite(
            self.observed_at
        ):
            raise ValueError("observation time must be finite")
        for value in (self.launch_closed, self.unit_stopped, self.descendants_empty):
            if type(value) is not bool:
                raise ValueError("cleanup gates require strict booleans")
        for value in (self.gpu_clients_absent, self.gpu_healthy):
            if value is not None and type(value) is not bool:
                raise ValueError("GPU probes require booleans or None")
        if not isinstance(self.probe_error, str):
            raise ValueError("probe_error must be a string")

    @property
    def lifecycle_verified(self) -> bool:
        """The original launch is closed and its process tree fully reaped."""
        return all(
            value is True
            for value in (self.launch_closed, self.unit_stopped, self.descendants_empty)
        )

    @property
    def verified(self) -> bool:
        return (
            self.lifecycle_verified
            and self.gpu_clients_absent is True
            and not self.probe_error
        )

    @property
    def sha256(self) -> str:
        return content_hash(asdict(self))

    @classmethod
    def from_dict(cls, raw: dict) -> CleanupReceipt:
        if "scope" in raw:
            if raw["scope"] != "execution_slot_v1":
                raise ValueError("unsupported cleanup receipt scope")
            return SlotCleanupReceipt(
                **{**raw, "owner": ExecutionOwner.from_dict(raw["owner"])}
            )
        return cls(**{**raw, "owner": ExecutionOwner.from_dict(raw["owner"])})


@dataclass(frozen=True, kw_only=True)
class SlotCleanupReceipt(CleanupReceipt):
    """Owned execution cleanup; physical GPU occupancy remains an observed fact.

    Only an explicitly selected shared-slot supervisor emits this receipt. It
    does not assert ownership of other GPU clients or change scientific scoring.
    Legacy receipts retain their original fields, serialization and digest.
    """

    slot: int
    slot_released: bool
    health_probe: dict
    health_probe_observed_at: float
    scope: str = "execution_slot_v1"

    def __post_init__(self) -> None:
        super().__post_init__()
        if self.scope != "execution_slot_v1":
            raise ValueError("unsupported slot cleanup receipt scope")
        if type(self.slot) is not int or self.slot not in (0, 1):
            raise ValueError("slot cleanup requires slot zero or one")
        if type(self.slot_released) is not bool:
            raise ValueError("slot release requires a strict boolean")
        if (
            type(self.health_probe_observed_at) not in (int, float)
            or not math.isfinite(self.health_probe_observed_at)
            or not 0 <= self.health_probe_observed_at <= self.observed_at
        ):
            raise ValueError("finite contemporaneous health observation required")
        probe = self.health_probe
        if type(probe) is not dict or set(probe) != {
            "clients_absent", "healthy", "error", "clients", "source"
        }:
            raise ValueError("complete raw GPU health probe required")
        if (
            probe["clients_absent"] is not self.gpu_clients_absent
            or probe["healthy"] is not self.gpu_healthy
            or type(probe["error"]) is not str
            or probe["error"] != self.probe_error
            or type(probe["source"]) is not str
            or type(probe["clients"]) not in (list, tuple)
        ):
            raise ValueError("slot receipt and raw GPU facts differ")
        for client in probe["clients"]:
            if (
                type(client) is not dict
                or type(client.get("pid")) is not int
                or client["pid"] <= 0
                or client.get("kind") not in {"compute", "graphics"}
            ):
                raise ValueError("raw GPU clients require positive PIDs and kind")
        if probe["clients"] and self.gpu_clients_absent is not False:
            raise ValueError("listed GPU clients cannot be absent or unknown")

    @property
    def verified(self) -> bool:
        return (
            self.lifecycle_verified
            and self.slot_released is True
            and type(self.gpu_clients_absent) is bool
            and self.gpu_healthy is True
            and not self.probe_error
            and self.health_probe["source"]
            == "container_shared_functional_exit_passive"
        )


@dataclass(frozen=True)
class Failure:
    code: str
    kind: FailureKind
    message: str = ""
    details: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if not self.code or not isinstance(self.kind, FailureKind):
            raise ValueError("failure requires a stable code and typed kind")

    @classmethod
    def from_dict(cls, raw: dict) -> Failure:
        return cls(
            **{
                **raw,
                "kind": FailureKind(raw["kind"]),
                "details": tuple(raw.get("details", ())),
            }
        )


class RuntimeFailure(RuntimeError):
    """A typed execution failure preserved across service, episode and group layers.

    A transient kind describes the cause, not permission to retry a rollout.
    Retry policy and the external cleanup receipt remain separate gates.
    """

    def __init__(self, failure: Failure) -> None:
        self.failure = failure
        super().__init__(failure.message or failure.code)


def execution_failure(
    error: Exception, *, code: str, details: tuple[str, ...] = ()
) -> Failure:
    """Normalize typed infrastructure causes at execution boundaries.

    Human log text and task outcomes never decide retry eligibility. Unknown
    exceptions keep the boundary's deterministic code for diagnosis.
    """
    if isinstance(error, RuntimeFailure):
        return error.failure
    if isinstance(error, OSError) and error.errno in {errno.ENOSPC, errno.EDQUOT}:
        return Failure(
            "storage_exhausted",
            FailureKind.TRANSIENT,
            f"{type(error).__name__}: {error}",
            (*details, f"errno={error.errno}"),
        )
    return Failure(
        code, FailureKind.DETERMINISTIC, f"{type(error).__name__}: {error}", details
    )


@dataclass(frozen=True)
class ExecutionBinding:
    """Persist with a lease; recovery must never substitute the current config."""

    key: GroupKey
    attempt_id: str
    host: str
    gpu: int
    runner_path: str
    output_uri: str
    source_sha256: str
    environment_sha256: str
    adapter_sha256: str

    def __post_init__(self) -> None:
        for value in (self.source_sha256, self.environment_sha256, self.adapter_sha256):
            require_sha256(value)
        if type(self.gpu) is not int or self.gpu < 0:
            raise ValueError("gpu must be nonnegative")
        if not all((self.attempt_id, self.host, self.runner_path, self.output_uri)):
            raise ValueError("complete execution binding required")
        parsed = urlsplit(self.output_uri)
        if parsed.query or parsed.fragment:
            raise ValueError("output location must not contain query or fragment")
        path = unquote(parsed.path)
        if not parsed.scheme and not path.startswith("/"):
            raise ValueError("output must be an absolute storage path or URI")
        normalized = posixpath.normpath(path) if path else ""
        if normalized == "/" or (not normalized and not parsed.netloc):
            raise ValueError("output must identify an attempt directory, not a root")
        canonical = (
            urlunsplit(
                (parsed.scheme.lower(), parsed.netloc.lower(), normalized, "", "")
            )
            if parsed.scheme
            else normalized
        )
        object.__setattr__(self, "output_uri", canonical)

    @property
    def sha256(self) -> str:
        return content_hash(asdict(self))

    @classmethod
    def from_dict(cls, raw: dict) -> ExecutionBinding:
        return cls(**{**raw, "key": GroupKey(**raw["key"])})


@dataclass(frozen=True)
class ConditionResult:
    binding_sha256: str
    condition: str
    execution: str  # completed / crashed / unsupported
    outcome: str  # success / task_failure / timeout / early_stop / crash / unsupported
    observation_count: int
    artifact_valid: bool
    delivery_valid: bool
    score_eligible: bool
    input_receipt_sha256: str | None = None
    exposure: str = "not_required"  # verified / no_exposure / not_required
    unsupported_code: str | None = None
    input_receipt_level: str = "policy_boundary"

    def __post_init__(self) -> None:
        require_sha256(self.binding_sha256)
        if self.input_receipt_sha256 is not None:
            require_sha256(self.input_receipt_sha256)
        if (
            not self.condition
            or type(self.observation_count) is not int
            or self.observation_count < 0
        ):
            raise ValueError("invalid condition or observation count")
        if self.execution not in {"completed", "crashed", "unsupported"}:
            raise ValueError("unknown execution status")
        if self.outcome not in {
            "success",
            "task_failure",
            "timeout",
            "early_stop",
            "policy_invalid_action",
            "crash",
            "unsupported",
        }:
            raise ValueError("unknown model outcome")
        if self.exposure not in {"verified", "no_exposure", "not_required"}:
            raise ValueError("unknown exposure status")
        if self.input_receipt_level not in {"policy_boundary", "tensor_boundary"}:
            raise ValueError("unknown input receipt boundary")
        for value in (self.artifact_valid, self.delivery_valid, self.score_eligible):
            if type(value) is not bool:
                raise ValueError("result gates must be explicit booleans")


def validate_group(
    protocol: FrozenProtocol,
    binding: ExecutionBinding,
    results: tuple[ConditionResult, ...],
) -> tuple[str, ...]:
    """Conjunction over one complete attempt; task success is NOT an eligibility gate."""
    if binding.key not in protocol.group_keys():
        return ("group_outside_protocol",)
    doc = protocol.document
    rules = doc["conditions"]
    ids = [result.condition for result in results]
    if len(ids) != len(set(ids)) or set(ids) != set(rules):
        return ("incomplete_or_duplicate_conditions",)
    errors: list[str] = []
    for result in results:
        prefix = result.condition + ":"
        rule = rules[result.condition]
        if result.binding_sha256 != binding.sha256:
            errors.append(prefix + "cross_attempt_or_binding_mismatch")
        if not result.artifact_valid:
            errors.append(prefix + "artifact_invalid")
        if binding.key.model in rule["unsupported_models"]:
            if not (
                result.execution == "unsupported"
                and result.outcome == "unsupported"
                and result.unsupported_code
                and not result.score_eligible
                and result.observation_count == 0
            ):
                errors.append(prefix + "typed_unsupported_required")
            continue
        if (
            result.execution != "completed"
            or result.outcome not in doc["acceptance"]["model_terminals"]
        ):
            errors.append(prefix + "non_model_terminal")
        if result.unsupported_code is not None:
            errors.append(prefix + "unexpected_unsupported_code")
        if result.observation_count < doc["acceptance"]["min_observations"]:
            errors.append(prefix + "insufficient_observations")
        if not result.score_eligible or not result.delivery_valid:
            errors.append(prefix + "ineligible_or_invalid_delivery")
        if rule["require_input_receipt"] and result.input_receipt_sha256 is None:
            errors.append(prefix + "missing_model_input_receipt")
        if (
            rule["require_input_receipt"]
            and rule["input_receipt_level"] == "tensor_boundary"
            and result.input_receipt_level != "tensor_boundary"
        ):
            errors.append(prefix + "model_input_evidence_too_weak")
        if rule["require_exposure"] and result.exposure != "verified":
            errors.append(prefix + "required_exposure_unverified")
    return tuple(errors)
