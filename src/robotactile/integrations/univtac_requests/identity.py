"""Explicit model identity checks, without campaign selection or execution.

The registered profile hashes below decode frozen request identities. They do not
select an onset, generate a fault, or authorize a new experiment.
"""

from __future__ import annotations

from robotactile.kernel.contracts import canonical_hash
from robotactile.model_support.policies.tactile_availability import (
    TactileAvailabilityMode,
    normalize_zero_shape,
)

from .contracts import LivePolicyKind, LiveUniVTACRunRequest

_AVAILABILITY_NOISE_SHA256 = {
    "s5_index0_availability_v1": (
        "ce7500553e0a4ffa5fea08c55760e7d321a79dbc5fc3e09e768512ed227a6d4b"
    ),
    "s5_index0_availability_v2": (
        "989d77b2f3eaadda6077bde431b653eaf110c3e96c8ff8be153659e7eb5c3a81"
    ),
    "s5_index5_availability_v1": (
        "6fdbc081e02c74301d2d4db6534f143ad56a0ed7177ba037a4b53aab67889921"
    ),
}


def expected_model_config_sha256(request: LiveUniVTACRunRequest, base: str) -> str:
    """Bind a declared frozen wrapper profile and explicit native shape."""
    profile = next(
        (
            name
            for name in _AVAILABILITY_NOISE_SHA256
            if request.base_system_id.endswith(f"-{name}")
        ),
        None,
    )
    if profile is None:
        return base
    if (
        TactileAvailabilityMode(request.tactile_availability_mode)
        is not TactileAvailabilityMode.ZERO_FILL
    ):
        raise ValueError("availability model binding requires zero_fill_v1")
    shape = normalize_zero_shape(request.tactile_zero_shape)
    if shape is None:
        raise ValueError(
            "availability binding requires an explicit native tactile_zero_shape"
        )
    return canonical_hash(
        {
            "base_config_sha256": base,
            "formal_profile": profile,
            "noise_contract_sha256": _AVAILABILITY_NOISE_SHA256[profile],
            "tactile_availability_mode": "zero_fill_v1",
            "tactile_zero_shape": list(shape),
            "baseline_policy": "preserve_model_native_v1",
        }
    )


def validate_official_n0_release_request(request: LiveUniVTACRunRequest) -> None:
    """Bind the released N0 integration; do not reinterpret retrained inputs."""
    if type(request) is not LiveUniVTACRunRequest:
        raise TypeError("request must be an exact LiveUniVTACRunRequest")
    if request.policy_kind is not LivePolicyKind.N0:
        raise ValueError("official N0 execution requires policy_kind=n0")
    if request.n0_action_per_frame != 12:
        raise ValueError("official N0 release requires n0_action_per_frame=12")
    if request.execute_action_steps != 24:
        raise ValueError("official N0 release requires execute_action_steps=24")
    if request.n0_prompt_override is not None:
        raise ValueError("official N0 release forbids n0_prompt_override")
    if any(
        value is not None
        for value in (
            request.retrained_prompt,
            request.retrained_control_hz,
            request.retrained_tactile_payload,
            request.n0_vtla_execution_profile,
        )
    ):
        raise ValueError("official N0 release forbids retrained policy options")
