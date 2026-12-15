"""Run the released 120 Hz UniVTAC ACT policy for the configured task."""

import os
from dataclasses import replace
from pathlib import Path

from robotouch import api
from robotouch.model_support.action_specs import QPOS8_ACTION_SPEC
from robotouch.model_support.model_resources import load_assets, policy_factory
from robotouch.model_support.policies.tactile_availability import ZeroFillTactilePolicy


def _path(name):
    if not os.environ.get(name):
        raise ValueError(f"Set {name} before running ACT. See examples/real_task/README.md")
    return Path(os.environ[name]).expanduser().absolute()


# Read and validate the original checkpoint, statistics and encoder before launch.
_assets, _device = load_assets(
    "act", _path("ROBOTOUCH_ACT_CONFIG"), source_root=_path("UNIVTAC_ROOT")
)
if _assets.profile.value != "univtac":
    raise ValueError("This example needs the UniVTAC ACT profile")

# The native policy also checks the episode task against this manifest at reset.
TASK = _assets.task_id

_identity = api.PolicyIdentity(
    system_id=f"official-act.{TASK}.univtac",
    checkpoint_sha256=_assets.checkpoint_sha256,
    config_sha256=_assets.config_sha256,
    action_spec=QPOS8_ACTION_SPEC,
    consumes_tactile=True,
    supports_structural_absence=True,
)
_native, _ = policy_factory(
    "act", _assets, replace(_identity, supports_structural_absence=False),
    task_id=TASK, prompt="", device=_device,
)


def make_policy(scope):
    """Create fresh ACT state and preserve its native missing-stream convention."""
    return ZeroFillTactilePolicy(_identity, _native(scope), (240, 320, 3))
