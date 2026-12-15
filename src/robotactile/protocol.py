"""Explicit, immutable protocol identity, independent of execution placement."""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Any

CONDITIONS = (
    "Clean",
    "F1",
    "F2",
    "F3",
    "F4",
    "F5",
    "F6",
    "F7",
    "T1",
    "T2",
    "T3",
    "C1",
    "C2",
    "A1",
    "A2",
)
MODEL_IDS = ("act", "dream_tac", "ftp1", "n0_twam", "n0_vtla")
MODEL_TERMINALS = frozenset(
    {"success", "task_failure", "timeout", "early_stop", "policy_invalid_action"}
)
NOISE_VALIDATION_PROFILE = "independent-delivery-v1"
TASK_VALIDATION_PROFILE = "recorded-lift-bottle-execution-v1"


def canonical_json(value: Any) -> str:
    """Reject non-JSON values and non-finite floats; preserve every semantic key."""

    def check(item: Any) -> None:
        if isinstance(item, Enum):
            check(item.value)
        elif isinstance(item, dict):
            if any(not isinstance(k, str) for k in item):
                raise ValueError("JSON object keys must be strings")
            for child in item.values():
                check(child)
        elif isinstance(item, (list, tuple)):
            for child in item:
                check(child)
        elif item is not None and type(item) not in (str, bool, int, float):
            raise ValueError(f"not a JSON value: {type(item).__name__}")

    check(value)
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)


def content_hash(value: Any) -> str:
    return hashlib.sha256(canonical_json(value).encode()).hexdigest()


def require_sha256(value: str) -> None:
    if not isinstance(value, str) or not re.fullmatch(r"[a-f0-9]{64}", value):
        raise ValueError("expected a lowercase SHA256")


def _unique(values: Any, name: str) -> None:
    if not isinstance(values, list) or not values or len(values) != len(set(values)):
        raise ValueError(f"{name} must be a nonempty unique list")


@dataclass(frozen=True)
class FrozenProtocol:
    """Own a canonical JSON string, never a caller-mutable nested dictionary.

    This is a new envelope, NOT a replacement hash for legacy frozen manifests.
    Original manifests and their original hashes belong in ``semantics``.
    """

    canonical: str

    def __post_init__(self) -> None:
        doc = json.loads(self.canonical)
        if doc.get("schema") != "robotactile.protocol.v1":
            raise ValueError("unsupported protocol schema")
        if not isinstance(doc.get("id"), str) or not doc["id"]:
            raise ValueError("protocol id is required")
        if doc.get("evidence_tier") not in (
            "synthetic",
            "engineering",
            "offline",
            "live",
        ):
            raise ValueError("declare evidence_tier explicitly")
        for field in ("models", "tasks", "seeds"):
            _unique(doc.get(field), field)
        for field in ("models", "tasks"):
            if any(not isinstance(v, str) or not v.strip() for v in doc[field]):
                raise ValueError(f"{field} must contain names")
        if any(type(s) is not int or s < 0 for s in doc["seeds"]):
            raise ValueError("seeds must be nonnegative integers")
        conditions = doc.get("conditions")
        if not isinstance(conditions, dict) or not conditions:
            raise ValueError("explicit condition rules required")
        for name, rule in conditions.items():
            if not isinstance(name, str) or not name:
                raise ValueError("condition ids must be nonempty strings")
            if set(rule) != {
                "unsupported_models",
                "require_input_receipt",
                "require_exposure",
                "input_receipt_level",
            }:
                raise ValueError(f"incomplete acceptance rule: {name}")
            unsupported = rule["unsupported_models"]
            if not isinstance(unsupported, list) or not set(unsupported) <= set(
                doc["models"]
            ):
                raise ValueError("unknown unsupported model")
            if any(
                type(rule[k]) is not bool
                for k in ("require_input_receipt", "require_exposure")
            ):
                raise ValueError("condition evidence requirements must be booleans")
            if rule["input_receipt_level"] not in (
                "policy_boundary",
                "tensor_boundary",
            ):
                raise ValueError("explicit input receipt boundary required")
        acceptance = doc.get("acceptance", {})
        if acceptance.get("id") != "complete-artifacts-v1":
            raise ValueError("explicit versioned acceptance required")
        terminals = acceptance.get("model_terminals")
        _unique(terminals, "model_terminals")
        if not set(terminals) <= MODEL_TERMINALS:
            raise ValueError("crash/unsupported is not a live model terminal")
        if (
            type(acceptance.get("min_observations")) is not int
            or acceptance["min_observations"] < 1
        ):
            raise ValueError("at least one observation required")
        if not isinstance(doc.get("semantics"), dict) or not doc["semantics"]:
            raise ValueError("bound semantic configuration is required")
        semantics = doc["semantics"]
        orders = semantics.get("condition_order_by_seed")
        if orders is not None:
            if not isinstance(orders, dict) or set(orders) != {
                str(seed) for seed in doc["seeds"]
            }:
                raise ValueError("condition orders must cover every frozen seed")
            for order in orders.values():
                _unique(order, "condition order")
                if set(order) != set(conditions):
                    raise ValueError(
                        "condition order must cover every condition exactly once"
                    )
        if "noise_validation" in semantics and (
            semantics["noise_validation"] != NOISE_VALIDATION_PROFILE
        ):
            raise ValueError("unknown noise_validation profile")
        if "task_validation" in semantics:
            if semantics["task_validation"] != TASK_VALIDATION_PROFILE:
                raise ValueError("unknown task_validation profile")
            if doc["tasks"] != ["lift_bottle"] or not isinstance(
                semantics.get("outcome_contract"), dict
            ):
                raise ValueError(
                    "task_validation requires lift_bottle and an explicit outcome_contract"
                )
        if canonical_json(doc) != self.canonical:
            raise ValueError("use FrozenProtocol.from_dict/load for canonical encoding")

    @classmethod
    def from_dict(cls, document: dict[str, Any]) -> FrozenProtocol:
        return cls(canonical_json(document))

    @classmethod
    def load(cls, path: Path) -> FrozenProtocol:
        def unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
            result: dict[str, Any] = {}
            for key, value in pairs:
                if key in result:
                    raise ValueError(f"duplicate JSON key: {key}")
                result[key] = value
            return result

        with path.open(encoding="utf-8") as stream:
            return cls.from_dict(json.load(stream, object_pairs_hook=unique_object))

    @property
    def document(self) -> dict[str, Any]:
        return json.loads(self.canonical)

    @property
    def sha256(self) -> str:
        return hashlib.sha256(self.canonical.encode()).hexdigest()

    def group_keys(self) -> tuple[GroupKey, ...]:
        doc = self.document
        return tuple(
            GroupKey(self.sha256, model, task, seed)
            for model in doc["models"]
            for task in doc["tasks"]
            for seed in doc["seeds"]
        )

    def condition_order(self, seed: int) -> tuple[str, ...]:
        doc = self.document
        if seed not in doc["seeds"]:
            raise ValueError("condition order seed is outside the frozen cohort")
        orders = doc["semantics"].get("condition_order_by_seed")
        return tuple(doc["conditions"] if orders is None else orders[str(seed)])


@dataclass(frozen=True)
class GroupKey:
    protocol_sha256: str
    model: str
    task: str
    seed: int

    def __post_init__(self) -> None:
        require_sha256(self.protocol_sha256)
        if (
            not self.model
            or not self.task
            or type(self.seed) is not int
            or self.seed < 0
        ):
            raise ValueError("invalid group identity")

    @property
    def token(self) -> str:
        return content_hash(self.__dict__)
