"""ACT, Dream-Tac, FTP-1 and N0-VTLA resource assembly in existing environments.

Request conversion, simulator/reset compatibility, model assets, clients and ACT
loading come from the installed package; no old RoboTactile checkout is needed.
No model-specific runner, scheduling, noise, scoring or result publication lives
here. Server argv/env are explicit deployment inputs, never inferred checkpoints.
"""

from __future__ import annotations

import os
from dataclasses import replace
from pathlib import Path

from legacy_univtac import components, load_request

from robotactile.artifacts import write_json
from robotactile.compat import validate_model_request
from robotactile.endpoint import command_with_port
from robotactile.model_support import model_resources
from robotactile.model_support.policies.tactile_availability import (
    TactileAvailabilityMode,
    ZeroFillTactilePolicy,
)
from robotactile.resources import ResourceScope
from robotactile.runtime import isolated_environment, start_local_service


def create(options: dict, output: Path, group_session=None) -> dict:
    """ComponentRuntime factory: prepare native resources without starting them.

    Only released/source-bound manifests are supported here. Retrained bundles
    need their own explicit builder; they must not inherit released defaults.
    """
    request, loaded, identity = load_request(options, output)
    model = request.policy_kind.value
    if model not in {"act", "n0_vtla", "ftp1_policy", "dream_tac"}:
        raise ValueError(f"unsupported released model: {model}")
    if request.retrained_prompt is not None:
        raise ValueError("retrained bundle requires an explicit resource builder")
    service = options.get("service")
    if (model == "act") != (service is None):
        raise ValueError(
            "ACT is in-process; other models require an owned local service"
        )
    if service is not None:
        if not isinstance(service, dict) or set(service) != {
            "command",
            "pythonpath",
            "environment",
            "cwd",
            "port",
            "startup_s",
        }:
            raise ValueError(
                "service requires command/pythonpath/environment/cwd/port/startup_s"
            )
        environment = isolated_environment(
            os.environ,
            pythonpath=tuple(service["pythonpath"]),
            environment=service["environment"],
        )
    mode = TactileAvailabilityMode(request.tactile_availability_mode.value)
    wrap_zero = mode is TactileAvailabilityMode.ZERO_FILL and model != "n0_vtla"
    inner_identity = (
        replace(identity, supports_structural_absence=False) if wrap_zero else identity
    )
    source_root = (
        request.upstream_root if model == "act" else Path(options["source_root"])
    )
    manifest, configured_device = model_resources.load_assets(
        model,
        Path(options["integration_config"]),
        source_root=source_root,
    )
    validate_model_request(request, manifest)
    endpoint = None
    if service is not None:
        scheme = "http" if model == "dream_tac" else "tcp"
        endpoint = f"{scheme}://127.0.0.1:{service['port']}"
    factory, chunk_size = model_resources.policy_factory(
        model,
        manifest,
        inner_identity,
        task_id=request.task_id,
        prompt=loaded.run_spec.prompt,
        endpoint=endpoint,
        device=request.act_device_name if model == "act" else configured_device,
        tactile_availability_mode=mode,
        tactile_zero_shape=request.tactile_zero_shape,
        execution_profile=request.n0_vtla_execution_profile,
    )
    # The public engine executes the adapter's native chunk. Never silently
    # remove a historical runner's stricter per-query execution cap.
    if request.execute_action_steps < chunk_size:
        raise ValueError(
            "frozen execute_action_steps truncates the native model chunk; explicit adapter profile required"
        )

    def policy_factory(scope: ResourceScope):
        policy = factory(scope)
        return (
            ZeroFillTactilePolicy(identity, policy, request.tactile_zero_shape)
            if wrap_zero
            else policy
        )

    def before_backend(scope: ResourceScope):
        if service is not None:
            server = start_local_service(
                scope,
                command=service["command"],
                command_factory=lambda port: command_with_port(
                    service["command"], service["port"], port
                ),
                environment=environment,
                cwd=service["cwd"],
                log=output / "server.log",
                port=0,
                startup_s=service["startup_s"],
                attempt_id=str(output.absolute()),
                expected_metadata={
                    "model": model,
                    "checkpoint_sha256": identity.checkpoint_sha256,
                    "config_sha256": identity.config_sha256,
                },
            )
            return server
        return None

    def bind_service(server):
        nonlocal factory
        if service is not None:
            actual_endpoint = f"{scheme}://{server.endpoint[0]}:{server.endpoint[1]}"
            factory, actual_chunk = model_resources.policy_factory(
                model,
                manifest,
                inner_identity,
                task_id=request.task_id,
                prompt=loaded.run_spec.prompt,
                endpoint=actual_endpoint,
                device=request.act_device_name if model == "act" else configured_device,
                tactile_availability_mode=mode,
                tactile_zero_shape=request.tactile_zero_shape,
                execution_profile=request.n0_vtla_execution_profile,
            )
            if actual_chunk != chunk_size:
                raise ValueError("endpoint placement changed the model action contract")

    write_json(
        output / "identity.json",
        {
            "evidence_tier": "non-formal-native-component-assembly",
            "source_request_sha256": options["request_sha256"],
            "loaded_content_sha256": loaded.content_sha256,
            "checkpoint_sha256": identity.checkpoint_sha256,
            "config_sha256": identity.config_sha256,
            "model": model,
            "action_execution_contract": options["action_execution_contract"],
            "success_predicate_id": loaded.run_spec.success_predicate_id,
            "formal_results_added": 0,
        },
    )
    return components(
        options, output, request, loaded, identity, policy_factory, before_backend,
        group_session=group_session,
        bind_service=bind_service,
    )
