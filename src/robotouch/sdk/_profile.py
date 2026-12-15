"""Compile a single preview condition with the default RoboTouch protocol."""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import replace
from importlib.resources import files
from pathlib import Path
from typing import Any

from robotouch.kernel.constants import SENSOR_SLOTS, operator_requires_rest_reference
from robotouch.kernel.manifests import FaultManifest
from robotouch.kernel.operator_parameters import rematerialization_inputs
from robotouch.kernel.rest_references import RestReferenceBundle
from robotouch.kernel.sampling import PHYSICAL_120HZ
from robotouch.noise_baseline import require_baseline_contract
from robotouch.noise_contract import materialize_noise_contract

_TEMPLATE = "mechanism_driven_v5_response_v2.json"


def load_default_contract() -> dict[str, Any]:
    """Read and validate a fresh copy of the default RoboTouch fault definitions."""
    # Wheels include the original file. Editable installs use the checkout.
    resource = files(__package__).joinpath(_TEMPLATE)
    if not resource.is_file():
        resource = Path(__file__).resolve().parents[3] / "examples" / "protocols" / _TEMPLATE
    contract = json.loads(resource.read_text(encoding="utf-8"))
    require_baseline_contract(contract)
    return contract


def preview_manifest(
    code: str,
    fps: int,
    seed: int,
    active_frames: int,
    rest: RestReferenceBundle | None,
    spatial_calibration: Mapping[str, Any] | None,
    *,
    _contract: dict | None = None,
) -> FaultManifest | None:
    """Keep reference timing and select just one operator for offline use."""
    contract = load_default_contract() if _contract is None else _contract
    label = "Clean" if code == "Clean" else f"{code}-s5"
    entries = {item["label"]: item for item in contract["live_conditions"]}
    if label not in entries:
        choices = ", ".join(key.removesuffix("-s5") for key in entries)
        raise ValueError(f"unknown fault {code!r}. Choose one of {choices}")
    entry = entries[label]
    if label == "Clean":
        return None
    if rest is None and operator_requires_rest_reference(
        entry["operator"],
        severity_registry=entry["registry"],
        dynamic_profile=contract["formal_profile"],
    ):
        raise ValueError(f"{code} requires rest= with a matching RestReferenceBundle")
    if entry.get("task_bound_spatial_calibration") and not spatial_calibration:
        raise ValueError(f"{code} requires the task's spatial_calibration")

    # Compile only this entry after checking the entire canonical template.
    # Unrelated operators must not require dummy rest or calibration artifacts.
    factor = fps // 60
    parent = materialize_noise_contract(
        {**contract, "live_conditions": [entry]},
        observation_horizon=1 + active_frames // factor,
        sample_period_s=1 / 60,
        operator_seed=seed,
        sensor_slots=SENSOR_SLOTS,
        rest_reference_sha256=rest.sha256 if rest is not None else "",
        spatial_calibration=spatial_calibration or {},
    )[label]
    if parent is None:
        raise ValueError(f"expected a registered operator for {code}")
    if factor == 1:
        return parent

    # The kernel reconstructs the 60 Hz events from the seed, then resamples
    # them with the historical 120 Hz transform. Never scale dose here.
    inputs = rematerialization_inputs(parent.operator_id, parent.parameters)
    inputs.update(sampling_transform=PHYSICAL_120HZ, sample_period_s=1 / 120)
    stop = parent.start_index + active_frames
    if "schedule_horizon" in inputs:
        inputs["schedule_horizon"] = stop
    return replace(parent, stop_index=stop, parameters=inputs)
