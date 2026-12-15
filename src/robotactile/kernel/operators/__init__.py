"""Canonical operator identities without an alternate execution registry."""

from robotactile.kernel.constants import CORE_OPERATOR_IDS as EXPECTED_OPERATOR_IDS


def operator_family(operator_id: str) -> str:
    """Resolve only a canonical ID; prefixes alone do not register operators."""
    if operator_id not in EXPECTED_OPERATOR_IDS:
        raise KeyError(f"unknown operator: {operator_id}")
    return {
        "A": "availability",
        "F": "fidelity",
        "T": "temporal",
        "C": "context",
    }[operator_id[0]]


def list_operator_ids() -> tuple[str, ...]:
    """List the exact canonical core IDs."""

    return tuple(sorted(EXPECTED_OPERATOR_IDS))


__all__ = [
    "EXPECTED_OPERATOR_IDS",
    "operator_family",
    "list_operator_ids",
]
