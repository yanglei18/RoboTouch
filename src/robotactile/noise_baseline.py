"""Enforce the approved noise baseline when preparing new batches only.

Historical FrozenProtocol loading deliberately does not use these checks.
"""

from __future__ import annotations

import json
import math
from importlib.resources import files
from typing import Any, NoReturn

from robotactile.protocol import content_hash


def _reject(field: str) -> NoReturn:
    raise ValueError(
        f"noise baseline mismatch: {field}; explicit authorization for a new "
        "baseline is required; do not adjust the frozen configuration silently"
    )


def load_noise_baseline() -> dict[str, Any]:
    """Read the packaged approved baseline without changing any artifacts."""
    baseline = json.loads(
        files("robotactile").joinpath("noise_baseline.json").read_text(encoding="utf-8")
    )
    if baseline.get("schema") != "robotactile.robustness_noise_baseline.v1":
        _reject("baseline schema")
    return baseline


def require_baseline_contract(contract: dict[str, Any]) -> None:
    """Require every contract field to match the approved canonical document."""
    baseline = load_noise_baseline()
    if content_hash(contract) != baseline["contract_content_sha256"]:
        _reject("canonical contract content_sha256")


def require_baseline_protocol(document: dict[str, Any]) -> dict[str, str]:
    """Validate a newly materialized protocol and return its baseline receipt."""
    baseline = load_noise_baseline()
    tasks = document.get("tasks")
    if not isinstance(tasks, list) or len(tasks) != 1 or not isinstance(tasks[0], str):
        _reject("exactly one supported task is required")
    task = tasks[0]
    semantics = document.get("semantics")
    if not isinstance(semantics, dict):
        _reject("semantics")
    manifests = semantics.get("manifests")
    if not isinstance(manifests, dict):
        _reject("semantics.manifests")
    f1 = manifests.get("F1-s5")
    parameters = f1.get("parameters") if isinstance(f1, dict) else None
    period = parameters.get("sample_period_s") if isinstance(parameters, dict) else None
    if type(period) not in (int, float) or not math.isfinite(period):
        _reject("F1-s5 sample_period_s")
    matches = [
        (name, profile)
        for name, profile in baseline["profiles"].items()
        if math.isclose(period, profile["sample_period_s"], rel_tol=0, abs_tol=1e-12)
    ]
    if len(matches) != 1:
        _reject("sample_period_s must identify an approved 60hz/120hz profile")
    profile_name, profile = matches[0]
    if task not in profile["tasks"]:
        _reject(f"unsupported task {task!r}; a Clean-only substitute is not allowed")
    pin = profile["tasks"][task]
    rules = {**baseline["protocol_rules"], **pin}
    seeds = document.get("seeds")
    if (
        not isinstance(seeds, list)
        or any(type(seed) is not int for seed in seeds)
        or seeds != baseline["seeds"]
    ):
        _reject(f"{task}: cohort seeds")
    if content_hash(document.get("acceptance")) != content_hash(rules["acceptance"]):
        _reject(f"{task}: acceptance")
    for field in ("noise_validation", "action_rejection_policy"):
        if semantics.get(field) != rules[field]:
            _reject(f"{task}: {field}")
    reset = semantics.get("reset_pairing")
    if not isinstance(reset, dict) or reset.get("profile") != rules["reset_pairing_profile"]:
        _reject(f"{task}: reset_pairing.profile")
    conditions = document.get("conditions")
    if not isinstance(conditions, dict) or set(conditions) != set(rules["conditions"]):
        _reject(f"{task}: condition set")
    for label, thresholds in rules["conditions"].items():
        expected = {**thresholds, "unsupported_models": []}
        if content_hash(conditions[label]) != content_hash(expected):
            _reject(f"{task}/{label}: evidence thresholds or unsupported_models")
    if set(manifests) != set(pin["manifest_sha256"]):
        _reject(f"{task}: manifest condition set")
    for label, expected_hash in pin["manifest_sha256"].items():
        if content_hash(manifests[label]) != expected_hash:
            _reject(f"{task}/{label}: complete materialized manifest content_sha256")
    if semantics.get("rest_reference_sha256") != pin["rest_reference_sha256"]:
        _reject(f"{task}: rest_reference_sha256")
    if content_hash(semantics.get("condition_order_by_seed")) != pin["condition_order_sha256"]:
        _reject(f"{task}: condition_order_by_seed")
    return {
        "baseline_id": baseline["id"],
        "profile": profile_name,
        "source_campaign": profile["source_campaign"],
        "baseline_content_sha256": content_hash(baseline),
    }
