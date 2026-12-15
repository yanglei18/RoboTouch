"""Reconstruct historical reset equivalence from immutable condition receipts.

No native resources are acquired. This checks recorded snapshot witnesses, not
an independent measurement of physical simulator truth.
"""

from robotactile.integrations.univtac_backend.pairing import (
    PAIRING_EVIDENCE_LEVEL,
    UniVTACPairedResetReceipt,
    UniVTACResetWitness,
)
from robotactile.kernel.contracts import canonical_hash
from robotactile.protocol import FrozenProtocol, require_sha256
from robotactile.results import ExecutionBinding


def validate_pairing_contract(protocol: FrozenProtocol) -> None:
    semantics = protocol.document["semantics"]
    pairing = semantics["reset_pairing"]
    if not isinstance(pairing, dict) or set(pairing) != {
        "profile",
        "backend_config_sha256",
    }:
        raise ValueError("explicit paired reset profile and backend identity required")
    if pairing["profile"] != PAIRING_EVIDENCE_LEVEL:
        raise ValueError("unknown paired reset profile")
    require_sha256(pairing["backend_config_sha256"])
    if "condition_order_by_seed" not in semantics:
        raise ValueError("paired reset requires explicit frozen condition orders")
    for seed in protocol.document["seeds"]:
        if protocol.condition_order(seed)[0] != "Clean":
            raise ValueError("paired reset requires Clean as the canonical condition")
    cases = semantics.get("component_cases", [])
    if not cases or any(not case.get("group_session") for case in cases):
        raise ValueError("paired reset requires group-owned component sessions")


def validate_paired_documents(
    protocol: FrozenProtocol, binding: ExecutionBinding, documents: dict[str, dict]
) -> None:
    validate_pairing_contract(protocol)
    order = protocol.condition_order(binding.key.seed)
    if set(documents) != set(order):
        raise ValueError("paired reset evidence is incomplete")
    previous = []
    canonical = None
    context_key = None
    session_id = None
    expected_config = protocol.document["semantics"]["reset_pairing"][
        "backend_config_sha256"
    ]
    for ordinal, condition in enumerate(order):
        document = documents[condition]
        reset, context = document["reset"], document["context"]
        raw = reset["diagnostics"]["paired_reset"]
        receipt = UniVTACPairedResetReceipt(
            **{
                **raw,
                "witnesses": tuple(
                    UniVTACResetWitness(**row) for row in raw["witnesses"]
                ),
            }
        )
        key = tuple(
            context[k]
            for k in (
                "task",
                "initial_seed",
                "exogenous_seed",
                "instruction",
                "action_spec",
            )
        )
        if context_key is None:
            context_key = key
        if (
            key != context_key
            or key[:2] != (binding.key.task, binding.key.seed)
            or (receipt.task_id, receipt.initial_seed, receipt.exogenous_seed)
            != key[:3]
            or receipt.config_sha256 != expected_config
            or receipt.all_exact is not True
            or len(receipt.witnesses) != ordinal + 1
            or raw["witnesses"][:-1] != previous
        ):
            raise ValueError("paired reset identity, prefix or coverage mismatch")
        witness = receipt.witnesses[-1]
        if (
            type(witness.ordinal) is not int
            or witness.ordinal != ordinal
            or type(witness.native_step_id) is not int
            or witness.native_step_id < 0
            or witness.exact_match is not True
            or witness.reset_mode
            != ("canonical_reset" if ordinal == 0 else "snapshot_replay")
        ):
            raise ValueError("paired reset mode or exactness mismatch")
        for digest in witness.equivalence_key[1:]:
            require_sha256(digest)
        if canonical is None:
            canonical = witness
            session_id = canonical_hash(
                {
                    "namespace": PAIRING_EVIDENCE_LEVEL,
                    "task_id": receipt.task_id,
                    "initial_seed": receipt.initial_seed,
                    "exogenous_seed": receipt.exogenous_seed,
                    "config_sha256": receipt.config_sha256,
                    "canonical_equivalence_key": witness.equivalence_key,
                }
            )
        if (
            witness.equivalence_key != canonical.equivalence_key
            or receipt.session_id != session_id
            or reset["simulator_state_sha256"] != witness.simulator_state_sha256
            or reset["diagnostics"]["native_step_id"] != witness.native_step_id
        ):
            raise ValueError("paired reset state differs from the canonical witness")
        previous = raw["witnesses"]
