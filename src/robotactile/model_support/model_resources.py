"""Released assets to lazy policy factories, independent of legacy requests.

The caller owns server/backend scheduling. Policies own their lazy clients;
ACT's partial native runtime is registered with the same ResourceScope.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

from robotactile.model_support.assets.io import integration_manifest, verify_source
from robotactile.model_support.closed_loop.contracts import PolicyIdentity
from robotactile.model_support.policies.tactile_availability import (
    TactileAvailabilityMode,
)
from robotactile.resources import ResourceScope


def load_assets(model: str, config: Path, *, source_root: Path):
    """Read installed assets and validate the actual files, without allocation."""
    path, device = integration_manifest(config, model)
    if model == "act":
        from .act_runtime import validate_assets
        from .assets.act import load_act_artifact_manifest

        manifest = load_act_artifact_manifest(path)
        if source_root.absolute() != manifest.upstream_root:
            raise ValueError("ACT source_root differs from manifest upstream_root")
        validate_assets(manifest)
    elif model == "n0_vtla":
        from .assets.n0_vtla import (
            load_n0_vtla_artifact_manifest,
            validate_n0_vtla_artifact,
        )

        manifest = load_n0_vtla_artifact_manifest(path)
        validate_n0_vtla_artifact(manifest)
    elif model == "ftp1_policy":
        from .assets.ftp1 import (
            load_ftp1_policy_artifact_manifest,
            validate_ftp1_policy_artifact,
        )

        manifest = load_ftp1_policy_artifact_manifest(path)
        validate_ftp1_policy_artifact(manifest)
    elif model == "dream_tac":
        from .assets.dream_tac import (
            load_dream_tac_artifact_manifest,
            validate_dream_tac_artifact,
        )

        manifest = load_dream_tac_artifact_manifest(path)
        validate_dream_tac_artifact(manifest)
    else:
        raise ValueError(f"unsupported released model: {model}")
    if model != "act":
        verify_source(model, source_root, manifest.external_commit)
    return manifest, device


def policy_factory(
    model: str,
    manifest,
    identity: PolicyIdentity,
    *,
    task_id: str,
    prompt: str,
    device: str,
    endpoint: str | None = None,
    tactile_availability_mode: TactileAvailabilityMode = TactileAvailabilityMode.REQUIRED,
    tactile_zero_shape: tuple[int, int, int] | None = None,
    execution_profile: str | None = None,
) -> tuple[Callable[[ResourceScope], object], int]:
    """Bind verified assets to model-specific inputs/actions, not a private loop.

    ACT's protocol-decorated identity must already be checked by the request
    converter. Native file loading always uses the manifest's original digest.
    """
    if (
        task_id != manifest.task_id
        or identity.checkpoint_sha256 != manifest.checkpoint_sha256
    ):
        raise ValueError("model task/checkpoint identity mismatch")
    if model != "act" and identity.config_sha256 != manifest.config_sha256:
        raise ValueError("model config identity mismatch")
    if model == "act":
        from .act_runtime import load_policy

        return lambda scope: load_policy(scope, manifest, identity, device=device), 1
    if not endpoint:
        raise ValueError("service model requires an explicit endpoint")
    if model == "n0_vtla":
        from .assets.n0_vtla import TRAINING_PROMPT
        from .policies.n0_vtla import OfficialN0VTLAPolicy, n0_vtla_execution_steps
        from .transport.n0_vtla import OfficialN0VTLAClient

        if prompt != TRAINING_PROMPT:
            raise ValueError("N0-VTLA instruction differs from released prompt")
        return lambda scope: OfficialN0VTLAPolicy(
            identity,
            lambda: OfficialN0VTLAClient(endpoint),
            task_id=task_id,
            tactile_availability_mode=tactile_availability_mode,
            tactile_zero_shape=tactile_zero_shape,
            execution_profile=execution_profile,
        ), n0_vtla_execution_steps(execution_profile, task_id)
    if model == "ftp1_policy":
        from .policies.ftp1_policy import OfficialFTP1Policy
        from .transport.ftp1 import OfficialFTP1PolicyClient

        if prompt != manifest.prompt:
            raise ValueError("FTP-1 instruction differs from released prompt")
        return lambda scope: OfficialFTP1Policy(
            identity,
            lambda: OfficialFTP1PolicyClient(
                endpoint, expected_metadata=manifest.transport_metadata()
            ),
            task_id=task_id,
        ), 1
    if model == "dream_tac":
        from .policies.dream_tac import DreamTacGripperMapping, OfficialDreamTacPolicy
        from .transport.dream_tac import OfficialDreamTacClient

        if prompt != manifest.instruction:
            raise ValueError("Dream-Tac instruction differs from the frozen request")
        return lambda scope: OfficialDreamTacPolicy(
            identity,
            lambda: OfficialDreamTacClient(endpoint),
            task_id=task_id,
            instruction=manifest.instruction,
            experiment_config=manifest.experiment_config,
            gripper_mapping=DreamTacGripperMapping(manifest.gripper_mapping),
            action_horizon=manifest.action_horizon,
            gripper_threshold=manifest.gripper_threshold,
            gripper_qpos_min=manifest.gripper_qpos_min,
            gripper_qpos_max=manifest.gripper_qpos_max,
        ), manifest.action_horizon
    raise ValueError(f"unsupported released model: {model}")
