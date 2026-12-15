"""Engineering validation and Clean assembly for the shared supervised path.

No scheduling, process management or scientific scoring lives here. Factories
only assemble EpisodeSpec; the shared runner/engine owns execution and recording.
"""

from __future__ import annotations

from copy import deepcopy
from dataclasses import replace
from pathlib import Path

from robotouch.artifacts import Validation, read_json
from robotouch.engine import EpisodeLimits, EpisodeSpec
from robotouch.evaluation import pre_reset_failure, validate_condition_receipt
from robotouch.kernel.manifests import FaultManifest
from robotouch.kernel.rest_references import RestReferenceBundle
from robotouch.protocol import (
    NOISE_VALIDATION_PROFILE,
    TASK_VALIDATION_PROFILE,
    FrozenProtocol,
    require_sha256,
)
from robotouch.results import ExecutionBinding, Failure, FailureKind, validate_group
from robotouch.runner import condition_path
from robotouch.worker import load_component

# These serialized component IDs are part of existing plan identities.
# Keep them stable across Python package renames. All resolve to this module.
_COMPONENT = "robotactile.qualification_runtime:"
CLEAN_FACTORY = _COMPONENT + "CleanRuntime"
CLEAN_VALIDATOR = _COMPONENT + "validate_clean_attempt"
ENGINEERING_VALIDATOR = _COMPONENT + "validate_engineering_attempt"
LIVE_VALIDATOR = _COMPONENT + "validate_live_attempt"


def clean_episode_spec(value: EpisodeSpec | dict) -> EpisodeSpec:
    """Shared check and thin compatibility for pre-EpisodeSpec Clean factories."""
    if isinstance(value, dict):
        if (
            set(value)
            - {
                "context",
                "limits",
                "backend_factory",
                "policy_factory",
                "fault",
                "reset_validator",
                "retain_observations",
            }
            or value.get("fault") is not None
        ):
            raise ValueError("factory must return Clean episode components only")
        value = EpisodeSpec(**value)
    if type(value) is not EpisodeSpec or any(
        item is not None
        for item in (value.fault, value.rest_references, value.fault_session)
    ):
        raise ValueError("factory must return Clean episode engine arguments only")
    return value


def bind_execution_policy(spec: EpisodeSpec, semantics: dict) -> EpisodeSpec:
    """Bind the explicit evaluator policy, without rewriting native budgets.

    Legacy factories need not know the new scoring policy. Omitted semantics
    leave their spec byte-for-byte equivalent; conflicting explicit choices are
    an error, not an implicit adapter override.
    """
    if "action_rejection_policy" not in semantics:
        return spec
    policy = EpisodeLimits.from_semantics(semantics).action_rejection_policy
    if spec.limits.action_rejection_policy not in {"strict_v1", policy}:
        raise ValueError("factory execution policy conflicts with frozen semantics")
    return replace(spec, limits=replace(spec.limits, action_rejection_policy=policy))


def clean_cases(protocol: FrozenProtocol) -> dict[tuple[str, str, int], dict]:
    """Validate the explicit engineering-only scope without loading any plugin."""
    doc = protocol.document
    rule = {
        "unsupported_models": [],
        "require_input_receipt": True,
        "require_exposure": False,
        "input_receipt_level": "policy_boundary",
    }
    semantics = doc["semantics"]
    if (
        doc["evidence_tier"] != "engineering"
        or doc["conditions"] != {"Clean": rule}
        or semantics.get("manifests") != {"Clean": None}
        or semantics.get("rest_reference_sha256") is not None
    ):
        raise ValueError(
            "supervised engineering qualification requires Clean-only semantics"
        )
    EpisodeLimits.from_semantics(semantics)
    return _cases(protocol, "clean_cases")


def _factory_descriptor(value: dict) -> None:
    if not isinstance(value, dict) or not isinstance(value.get("options"), dict):
        raise ValueError("component factory options must be an explicit object")
    factory = value.get("factory")
    if not isinstance(factory, str):
        raise ValueError("component factory must be an explicit module:attribute")
    module, separator, name = factory.partition(":")
    if not module or not separator or not name.isidentifier():
        raise ValueError("component factory must be an explicit module:attribute")
    require_sha256(value["factory_sha256"])


def _cases(protocol: FrozenProtocol, field: str) -> dict[tuple[str, str, int], dict]:
    cases = {}
    for case in protocol.document["semantics"][field]:
        _factory_descriptor(case)
        key = (case["model"], case["task"], case["seed"])
        if key in cases:
            raise ValueError(f"duplicate {field} qualification case")
        cases[key] = case
    if set(cases) != {(key.model, key.task, key.seed) for key in protocol.group_keys()}:
        raise ValueError(f"{field} must exactly cover the frozen cohort")
    return cases


def component_cases(protocol: FrozenProtocol) -> dict[tuple[str, str, int], dict]:
    """Frozen assembly inputs, with an optional source-bound rest provider."""
    cases = _cases(protocol, "component_cases")
    expected_rest = protocol.document["semantics"].get("rest_reference_sha256")
    for case in cases.values():
        session = case.get("group_session")
        if session is not None:
            _factory_descriptor(session)
            if set(session) != {"factory", "factory_sha256", "options"}:
                raise ValueError("group session needs factory, source hash and options")
        reference = case.get("rest_reference")
        if (reference is None) != (expected_rest is None):
            raise ValueError(
                "component rest provider must match frozen rest declaration"
            )
        if reference is not None:
            _factory_descriptor(reference)
            if set(reference) != {"factory", "factory_sha256", "options"}:
                raise ValueError("rest provider needs factory, source hash and options")
    return cases


class CleanRuntime:
    """Adapt existing (options, output) factories; no acquisition or private loop."""

    def __init__(self, protocol: FrozenProtocol, binding: ExecutionBinding) -> None:
        self.semantics = protocol.document["semantics"]
        self.case = clean_cases(protocol)[
            (binding.key.model, binding.key.task, binding.key.seed)
        ]
        self.output = Path(binding.output_uri) / "components"

    def prepare_condition(self, condition: str) -> EpisodeSpec:
        if condition != "Clean":
            raise ValueError("CleanRuntime cannot execute faults")
        self.output.mkdir(exist_ok=False)
        factory = load_component(self.case["factory"], self.case["factory_sha256"])
        return bind_execution_policy(
            clean_episode_spec(factory(self.case["options"], self.output)),
            self.semantics,
        )

    def close(self) -> None:
        # Resources are acquired by lazy factories inside the engine's scope.
        # NodeSupervisor, not this adapter, verifies external process cleanup.
        pass


class ComponentRuntime:
    """Compose native Clean components with frozen faults, never run an episode.

    Base factories have the existing (options, output) signature. Rest providers
    take only options and return immutable RestReferenceBundle values. Neither
    provider may acquire native resources during this assembly step.
    """

    def __init__(self, protocol: FrozenProtocol, binding: ExecutionBinding) -> None:
        receipt_protocol(protocol)
        self.semantics = protocol.document["semantics"]
        self.case = component_cases(protocol)[
            (binding.key.model, binding.key.task, binding.key.seed)
        ]
        self.output = Path(binding.output_uri) / "components"
        self.group_session = None
        descriptor = self.case.get("group_session")
        if descriptor is not None:
            factory = load_component(
                descriptor["factory"], descriptor["factory_sha256"]
            )
            self.group_session = factory(deepcopy(descriptor["options"]))

    def prepare_condition(self, condition: str) -> EpisodeSpec:
        manifest = self.semantics["manifests"][condition]
        condition_path(self.output, condition)
        output = self.output / condition
        output.mkdir(parents=True, exist_ok=False)
        rest = None
        reference = self.case.get("rest_reference")
        if reference is not None:
            provider = load_component(reference["factory"], reference["factory_sha256"])
            rest = provider(deepcopy(reference["options"]))
            if (
                type(rest) is not RestReferenceBundle
                or rest.sha256 != self.semantics["rest_reference_sha256"]
            ):
                raise ValueError("component rest payload differs from frozen reference")
        factory = load_component(self.case["factory"], self.case["factory_sha256"])
        kwargs = (
            {} if self.group_session is None else {"group_session": self.group_session}
        )
        spec = clean_episode_spec(
            factory(deepcopy(self.case["options"]), output, **kwargs)
        )
        return replace(
            bind_execution_policy(spec, self.semantics),
            fault=FaultManifest.from_dict(manifest) if manifest is not None else None,
            rest_references=rest,
        )

    def close(self) -> None:
        # Episode leases close first; the optional group owner closes last.
        if self.group_session is not None:
            self.group_session.close()


def engineering_protocol(protocol: FrozenProtocol) -> None:
    """Check the receipt-only engineering domain without loading user plugins.

    Frozen fault/rest settings constrain execution, not independently verified
    physical input use. Stronger evidence requirements need a qualified validator.
    """
    doc = protocol.document
    if doc["evidence_tier"] != "engineering":
        raise ValueError("engineering qualification requires the engineering tier")
    _receipt_protocol(protocol)


def live_protocol(protocol: FrozenProtocol) -> None:
    """Live execution with independently checked delivery and recorded task facts.

    This deliberately does not certify tensor use, physical exposure or the
    completeness of simulator facts. Those requirements need another validator.
    No existing engineering protocol or publication is upgraded by this API.
    """
    doc = protocol.document
    semantics = doc["semantics"]
    if (
        doc["evidence_tier"] != "live"
        or semantics.get("noise_validation") != NOISE_VALIDATION_PROFILE
        or semantics.get("task_validation") != TASK_VALIDATION_PROFILE
    ):
        raise ValueError(
            "live execution requires frozen noise and recorded-task validation"
        )
    from robotouch.task_outcomes import LiftBottleOutcomeContract

    contract = LiftBottleOutcomeContract(**semantics["outcome_contract"])
    if (contract.max_actions, contract.max_queries) != (
        semantics["max_actions"],
        semantics["max_queries"],
    ):
        raise ValueError("recorded-task contract and episode limits differ")
    _receipt_protocol(protocol)


def receipt_protocol(protocol: FrozenProtocol) -> None:
    """One component-assembly boundary for the two explicitly supported tiers."""
    if protocol.document["evidence_tier"] == "live":
        live_protocol(protocol)
    else:
        engineering_protocol(protocol)


def supervised_protocol(config: dict) -> FrozenProtocol:
    """Shared node/fleet preflight; no plugin import or resource acquisition."""
    protocol = FrozenProtocol.from_dict(config["protocol"])
    tier = protocol.document["evidence_tier"]
    validator = config["validator"]
    if tier == "engineering":
        if validator == CLEAN_VALIDATOR:
            clean_cases(protocol)
            if any(job["factory"] != CLEAN_FACTORY for job in config["jobs"]):
                raise ValueError(
                    "Clean qualification plans use the shared Clean runtime"
                )
        elif validator == ENGINEERING_VALIDATOR:
            engineering_protocol(protocol)
        else:
            raise ValueError(
                "engineering plans require a shared engineering receipt validator"
            )
    elif tier == "live":
        if validator != LIVE_VALIDATOR:
            raise ValueError("live plans require the shared live execution validator")
        live_protocol(protocol)
    elif tier != "synthetic":
        raise ValueError("supervise does not launch offline campaigns")
    return protocol


def _receipt_protocol(protocol: FrozenProtocol) -> None:
    doc = protocol.document
    semantics, conditions = doc["semantics"], doc["conditions"]
    EpisodeLimits.from_semantics(semantics)
    manifests = semantics.get("manifests")
    if not isinstance(manifests, dict) or set(manifests) != set(conditions):
        raise ValueError("manifests must exactly cover frozen conditions")
    rest = semantics.get("rest_reference_sha256")
    if rest is not None:
        require_sha256(rest)
    if "component_cases" in semantics:
        component_cases(protocol)
    if "reset_pairing" in semantics:
        from robotouch.integrations.univtac_backend.pairing_evidence import (
            validate_pairing_contract,
        )

        validate_pairing_contract(protocol)
    for condition, rule in conditions.items():
        condition_path(Path("output"), condition)
        if (
            rule["require_input_receipt"] is not True
            or rule["require_exposure"]
            or rule["input_receipt_level"] != "policy_boundary"
        ):
            raise ValueError(
                "receipt validation requires policy_boundary input receipts "
                "and cannot certify tensor_boundary or exposure"
            )
        manifest = manifests[condition]
        if condition == "Clean":
            if manifest is not None:
                raise ValueError("Clean must not declare a fault manifest")
        else:
            if manifest is None:
                raise ValueError(
                    "non-Clean conditions require an explicit fault manifest"
                )
            fault = FaultManifest.from_dict(manifest)
            reference = fault.parameters.get("rest_reference_sha256")
            if reference is not None and reference != rest:
                raise ValueError("fault rest reference differs from frozen semantics")


def validate_clean_attempt(
    protocol: FrozenProtocol,
    binding: ExecutionBinding,
    payload: Path,
    *,
    max_condition_bytes: int = 32 * 1024 * 1024,
) -> Validation:
    """Rebuild Clean integrity from the published snapshot, never worker flags.

    An accepted engineering artifact is not a formal result or a task-success
    decision. External cleanup is independently required by ArtifactStore.
    """
    clean_cases(protocol)
    return _validate_attempt(protocol, binding, payload, max_condition_bytes)


def validate_engineering_attempt(
    protocol: FrozenProtocol,
    binding: ExecutionBinding,
    payload: Path,
    *,
    max_condition_bytes: int = 32 * 1024 * 1024,
) -> Validation:
    """Rebuild every declared condition; never certify science or tensor exposure.

    External cleanup is required by ArtifactStore. A stopped/crashed group stays
    incomplete; neither candidate claims nor other attempts can fill its gaps.
    """
    engineering_protocol(protocol)
    return _validate_attempt(protocol, binding, payload, max_condition_bytes)


def validate_live_attempt(
    protocol: FrozenProtocol,
    binding: ExecutionBinding,
    payload: Path,
    *,
    max_condition_bytes: int = 32 * 1024 * 1024,
) -> Validation:
    """Validate a complete live attempt, not independent world-truth scoring.

    Uses the same immutable publication, condition checks and external cleanup
    as engineering runs, with mandatory offline noise and recorded-task checks.
    """
    live_protocol(protocol)
    return _validate_attempt(protocol, binding, payload, max_condition_bytes)


def _validate_attempt(
    protocol: FrozenProtocol,
    binding: ExecutionBinding,
    payload: Path,
    max_condition_bytes: int,
) -> Validation:
    try:
        candidate = read_json(payload / "candidate.json")
    except FileNotFoundError:
        return Validation((), Failure("worker_lost", FailureKind.TRANSIENT))
    if (
        candidate.get("schema") != "robotactile.worker-candidate.v1"
        or candidate.get("binding_sha256") != binding.sha256
        or candidate.get("protocol_sha256") != protocol.sha256
        or candidate.get("phase")
        not in ("constructing", "condition_terminal", "conditions_finished", "closed")
    ):
        raise ValueError("foreign or invalid worker candidate")
    failure = (
        Failure.from_dict(candidate["failure"]) if candidate.get("failure") else None
    )
    results = []
    paired_documents = {}
    requires_pairing = "reset_pairing" in protocol.document["semantics"]
    pairing_interrupted = False
    for condition in protocol.document["conditions"]:
        try:
            document = read_json(
                condition_path(payload / "output", condition),
                max_bytes=max_condition_bytes,
            )
        except FileNotFoundError:
            return Validation(
                tuple(results),
                failure or Failure("condition_artifact_missing", FailureKind.PROTOCOL),
            )
        result = validate_condition_receipt(protocol, binding, condition, document)
        results.append(result)
        if requires_pairing:
            # Cross-condition pairing reads only these metadata fields. Do not
            # retain every condition's multi-GB observation archive until the
            # group finishes; its full receipt has already been checked above.
            paired_documents[condition] = {
                "reset": document["reset"],
                "context": document["context"],
            }
            if failure is not None and result.execution == "crashed":
                recorded = pre_reset_failure(document["episode"], document["reset"])
                if recorded is not None and (recorded.code, recorded.kind) == (
                    failure.code, failure.kind
                ):
                    pairing_interrupted = True
        # Release before parsing the next condition, including without pairing.
        del document
    # A typed crash before reset has no paired witness. Preserve that group
    # failure even when it occurs in the final condition. Acceptance still
    # requires the full pairing check whenever no failure is recorded.
    if requires_pairing and not pairing_interrupted:
        from robotouch.integrations.univtac_backend.pairing_evidence import (
            validate_paired_documents,
        )

        validate_paired_documents(protocol, binding, paired_documents)
    # validate_condition_receipt checks episode integrity without requiring a
    # cooperative close: ArtifactStore separately requires verified external
    # cleanup, including when native close hangs after the episode checkpoint.
    if failure is None and validate_group(protocol, binding, tuple(results)):
        failure = Failure("worker_incomplete", FailureKind.DETERMINISTIC)
    return Validation(tuple(results), failure)
