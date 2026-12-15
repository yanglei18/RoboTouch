"""Optional frozen-request bridge; execution remains in the public engine.

This deployment boundary reads frozen request JSON through the installed package.
The legacy name preserves existing factory paths. No legacy runner,
artifact exporter, fault implementation or scheduler is invoked.
"""

from __future__ import annotations

import hashlib
from dataclasses import replace
from pathlib import Path
from typing import Callable

from robotactile.artifacts import write_json
from robotactile.compat import create_univtac_backend as create_backend
from robotactile.compat import validate_reset
from robotactile.engine import EpisodeLimits
from robotactile.model_support.closed_loop.contracts import (
    PolicyEpisodeContext,
    PolicyIdentity,
)
from robotactile.resources import ResourceScope
from robotactile.task_evidence import LIFT_BOTTLE_PREDICATE_ID


def load_request(options: dict, output: Path) -> tuple:
    from robotactile.integrations.univtac_requests.loading import (
        load_live_univtac_request,
        load_live_univtac_run,
    )
    from robotactile.integrations.univtac_requests.values import (
        live_univtac_request_to_dict,
    )

    for name in ("task_evidence", "retain_observations"):
        if type(options.get(name, False)) is not bool:
            raise ValueError(f"{name} must be a bool")
    source = Path(options["request"])
    if hashlib.sha256(source.read_bytes()).hexdigest() != options["request_sha256"]:
        raise ValueError("source request changed")
    original = load_live_univtac_request(source)
    if original.condition.value != "clean" or original.fault_manifest_path is not None:
        raise ValueError(
            "this component assembly accepts Clean only; faults belong to ComponentRuntime"
        )
    request = replace(
        original, output_dir=output / "legacy-output", runtime_dir=output / "runtime"
    )
    loaded = load_live_univtac_run(request)
    if options.get("task_evidence", False) and (
        request.task_id != "lift_bottle"
        or loaded.run_spec.success_predicate_id != LIFT_BOTTLE_PREDICATE_ID
    ):
        raise ValueError("task_evidence requires the pinned lift-bottle predicate")
    old = loaded.policy_identity
    identity = PolicyIdentity(
        old.system_id,
        old.checkpoint_sha256,
        old.config_sha256,
        old.action_spec,
        old.consumes_tactile,
        old.supports_structural_absence,
    )
    write_json(output / "source-request.json", live_univtac_request_to_dict(original))
    write_json(output / "execution-request.json", live_univtac_request_to_dict(request))
    return request, loaded, identity


def components(
    options: dict,
    output: Path,
    request,
    loaded,
    identity: PolicyIdentity,
    policy_factory: Callable,
    before_backend: Callable[[ResourceScope], object] | None = None,
    group_session=None,
    *,
    bind_service: Callable[[object], None] | None = None,
) -> dict:
    """One native backend/episode assembly shared by all model families.

    Service factories return a borrowed handle; bind_service installs it in
    this episode's client factory. A paired session owns and returns the same
    handle across independently constructed condition assemblies.
    """
    if bind_service is not None and before_backend is None:
        raise ValueError("service binding requires a service factory")

    def backend_factory(scope: ResourceScope):
        if before_backend is not None:
            if group_session is None:
                service = before_backend(scope)
            else:
                service = group_session.start_service(before_backend)
            if bind_service is not None:
                bind_service(service)

        def startup_stage(stage: str) -> None:
            write_json(output / "backend-startup.json", {"stage": stage}, replace=True)

        return create_backend(
            scope,
            config=loaded.backend_config,
            upstream_root=request.upstream_root,
            initial_seed=loaded.trial.initial_seed,
            launcher_args=request.launcher_args,
            device=request.simulator_device,
            action_execution_contract=options["action_execution_contract"],
            runtime_dir=request.runtime_dir,
            success_predicate_id=loaded.run_spec.success_predicate_id,
            stage_observer=startup_stage,
            capture_task_checks=options.get("task_evidence", False),
            **({} if group_session is None else {"paired_session": group_session}),
        )

    return dict(
        context=PolicyEpisodeContext(
            "qualification-" + loaded.trial.sha256,
            loaded.trial.task,
            loaded.trial.initial_seed,
            loaded.trial.exogenous_seed,
            loaded.run_spec.prompt,
            identity.action_spec,
        ),
        limits=EpisodeLimits(
            (request.max_observation_steps - 1)
            // (6 if request.tactile_source_hz == 60 else 1),
            request.max_control_cycles,
            invalid_action_policy=loaded.run_spec.invalid_action_policy.value,
            scoring_wall_timeout_s=(
                loaded.run_spec.wall_timeout_s
                if loaded.run_spec.wall_timeout_role.value == "scoring_boundary_v1"
                else None
            ),
        ),
        backend_factory=backend_factory,
        policy_factory=policy_factory,
        reset_validator=lambda receipt: validate_reset(
            receipt, request.initial_state_policy
        ),
        retain_observations=options.get("retain_observations", False),
    )
