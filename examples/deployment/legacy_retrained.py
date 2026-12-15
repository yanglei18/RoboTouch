"""Explicit frozen retrained resources for the shared ComponentRuntime.

Historical request JSON is decoded by the installed package, not an old checkout.
Policies, clients, episode execution and cleanup belong to the new package.
"""

from __future__ import annotations

import json
import os
import subprocess
from copy import deepcopy
from dataclasses import replace
from pathlib import Path

from legacy_univtac import components, load_request

from robotactile.artifacts import write_json
from robotactile.endpoint import command_with_port
from robotactile.kernel.contracts import canonical_hash
from robotactile.model_support.assets.io import file_sha256
from robotactile.model_support.policies.tactile_availability import (
    TactileAvailabilityMode,
    ZeroFillTactilePolicy,
)
from robotactile.resources import ResourceScope
from robotactile.runtime import isolated_environment, start_local_service


def validate_binding(binding: dict, request: object) -> None:
    """Bind the source request to its source binding, including wrapper identity."""
    from robotactile.integrations.univtac_requests.identity import (
        expected_model_config_sha256,
    )

    model = request.policy_kind.value
    if model not in {"dream_tac", "ftp1_policy", "n0_vtla"}:
        raise ValueError("unsupported retrained model")
    if binding["model"] != model or request.retrained_prompt is None:
        raise ValueError("retrained binding/request model mismatch")
    # This is a historical semantic ID, not always a digest of the final file:
    # FTP metadata and some Dream runtime fields were appended afterwards.
    # create() separately verifies the caller-pinned digest of the whole file.
    digest = binding["binding_sha256"]
    entry = binding["tasks"][request.task_id]
    profile = binding.get("evaluation", {}).get("n0_vtla_execution_profile")
    config = {"binding": digest, "task": entry}
    if profile is not None:
        config["n0_vtla_execution_profile"] = profile
    expected = {
        "checkpoint_sha256": binding["checkpoint_sha256"],
        "dataset_sha256": binding["dataset_sha256"],
        "config_sha256": expected_model_config_sha256(request, canonical_hash(config)),
        "n0_source_commit": binding["source_commit"],
        "n0_normalizer_sha256": binding["normalizer_sha256"],
        "n0_serve_bundle_sha256": digest,
        "n0_prompt_manifest_sha256": canonical_hash({request.task_id: entry["prompt"]}),
        "retrained_prompt": entry["prompt"],
        "retrained_control_hz": binding["control_hz"],
        "retrained_tactile_payload": binding["tactile_payload"],
        "n0_vtla_execution_profile": profile,
    }
    for name, value in expected.items():
        if getattr(request, name) != value:
            raise ValueError(f"retrained request {name} differs from source binding")


def validate_service_binding(
    source: dict, runtime: dict, request: object, port: int
) -> None:
    """Allow scheduling/recording changes, while retaining the scientific binding."""
    expected_scheme = "http" if source["model"] == "dream_tac" else "tcp"
    if (
        runtime["port"] != port
        or runtime["endpoint"] != f"{expected_scheme}://127.0.0.1:{port}"
    ):
        raise ValueError("service binding endpoint differs from owned service")
    left, right = deepcopy(source), deepcopy(runtime)
    for value in (left, right):
        for key in (
            "binding_sha256",
            "parent_binding_sha256",
            "endpoint",
            "port",
            "execution_host",
        ):
            value.pop(key, None)
    left_eval, right_eval = left.pop("evaluation", {}), right.pop("evaluation", {})
    right_eval.pop("tensor_witness_dir", None)
    left_eval.pop("tensor_witness_dir", None)
    if request.base_system_id.endswith("-s5_index0_availability_v2"):
        expected = {
            "formal_profile": "s5_index0_availability_v2",
            "tactile_availability_mode": request.tactile_availability_mode.value,
            "tactile_zero_shape": list(request.tactile_zero_shape),
        }
        for key, value in expected.items():
            if right_eval.pop(key, None) != value:
                raise ValueError(f"service binding {key} differs from request")
            left_eval.pop(key, None)
    if left_eval != right_eval:
        raise ValueError("service binding changed frozen evaluation fields")
    if source["model"] == "ftp1_policy":
        for task, entry in left["tasks"].items():
            metadata = entry["transport_metadata"]
            served = right["tasks"][task]["transport_metadata"]
            if served.get("serve_bundle_sha256") != runtime["binding_sha256"]:
                raise ValueError("FTP service metadata binding identity mismatch")
            metadata.pop("serve_bundle_sha256", None)
            served.pop("serve_bundle_sha256", None)
    if left != right:
        raise ValueError("service binding changed frozen scientific fields")


def validate_assets(binding: dict) -> None:
    """Validate installed source/checkpoint bytes without loading a model."""
    commit = subprocess.run(
        ["git", "-C", binding["source_root"], "rev-parse", "HEAD"],
        check=True,
        text=True,
        capture_output=True,
    ).stdout.strip()
    if commit != binding["source_commit"]:
        raise ValueError("retrained source commit mismatch")
    root = Path(binding["checkpoint_root"])
    tables = [(root, binding["checkpoint_members"])]
    if "normalizer_members" in binding:
        tables.append((root, binding["normalizer_members"]))
    if "inference_asset_members" in binding:
        tables.append(
            (Path(binding["dataset_stats"]).parent, binding["inference_asset_members"])
        )
    for base, members in tables:
        for name, expected in members.items():
            path = base / name
            if Path(name).is_absolute() or ".." in Path(name).parts:
                raise ValueError("invalid retrained member path")
            if (
                path.stat().st_size != expected["size_bytes"]
                or file_sha256(path) != expected["sha256"]
            ):
                raise ValueError(f"retrained asset changed: {path}")


def policy_factory(
    binding: dict,
    request: object,
    identity: object,
    endpoint: str,
    service_binding: dict | None = None,
):
    """Use the original retrained adapter parameters without a private loop."""
    model, task = binding["model"], request.task_id
    entry = binding["tasks"][task]
    mode = TactileAvailabilityMode(request.tactile_availability_mode.value)
    wrap = mode is TactileAvailabilityMode.ZERO_FILL and model != "n0_vtla"
    inner = replace(identity, supports_structural_absence=False) if wrap else identity
    if model == "n0_vtla":
        from robotactile.model_support.policies.n0_vtla import OfficialN0VTLAPolicy
        from robotactile.model_support.policies.n0_vtla_execution import (
            n0_vtla_execution_steps,
        )
        from robotactile.model_support.transport.n0_vtla import OfficialN0VTLAClient

        size = n0_vtla_execution_steps(request.n0_vtla_execution_profile, task)

        def make():
            return OfficialN0VTLAPolicy(
                inner,
                lambda: OfficialN0VTLAClient(endpoint, timeout_ms=600000),
                task_id=task,
                training_prompt=entry["prompt"],
                tactile_availability_mode=mode,
                tactile_zero_shape=request.tactile_zero_shape,
                execution_profile=request.n0_vtla_execution_profile,
            )
    elif model == "ftp1_policy":
        from robotactile.model_support.policies.ftp1_policy import OfficialFTP1Policy
        from robotactile.model_support.transport.ftp1 import OfficialFTP1PolicyClient

        size = 1

        def make():
            return OfficialFTP1Policy(
                inner,
                lambda: OfficialFTP1PolicyClient(
                    endpoint,
                    expected_metadata=(service_binding or binding)["tasks"][task][
                        "transport_metadata"
                    ],
                    timeout_ms=600000,
                    retrained_task=(task, entry["prompt"], entry["use_wrist"]),
                ),
                task_id=task,
                training_prompt=entry["prompt"],
                use_wrist=entry["use_wrist"],
            )
    else:
        from robotactile.model_support.policies.dream_tac import (
            DreamTacGripperMapping,
            OfficialDreamTacPolicy,
        )
        from robotactile.model_support.transport.dream_tac import OfficialDreamTacClient

        size = 20

        def make():
            return OfficialDreamTacPolicy(
                inner,
                lambda: OfficialDreamTacClient(endpoint, timeout_s=600),
                task_id=task,
                instruction=entry["prompt"],
                experiment_config=binding["experiment_config"],
                gripper_mapping=DreamTacGripperMapping.DIRECT_QPOS,
                action_horizon=size,
                gripper_qpos_min=binding["gripper_qpos_min"],
                gripper_qpos_max=binding["gripper_qpos_max"],
            )

    if request.execute_action_steps != size:
        raise ValueError(
            "frozen execute_action_steps differs from native retrained chunk"
        )

    def create_policy(scope: ResourceScope):
        policy = make()
        return (
            ZeroFillTactilePolicy(identity, policy, request.tactile_zero_shape)
            if wrap
            else policy
        )

    return create_policy


def create(options: dict, output: Path, group_session=None) -> dict:
    request, loaded, identity = load_request(options, output)
    source = Path(options["binding"])
    if file_sha256(source) != options["binding_sha256"]:
        raise ValueError("source binding changed")
    binding = json.loads(source.read_text())
    validate_binding(binding, request)
    service = options["service"]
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
    service_source = Path(options["service_binding"])
    if file_sha256(service_source) != options["service_binding_sha256"]:
        raise ValueError("service binding changed")
    service_binding = json.loads(service_source.read_text())
    validate_service_binding(binding, service_binding, request, service["port"])
    validate_assets(binding)
    environment = isolated_environment(
        os.environ,
        pythonpath=tuple(service["pythonpath"]),
        environment=service["environment"],
    )
    scheme = "http" if binding["model"] == "dream_tac" else "tcp"
    factory = policy_factory(
        binding,
        request,
        identity,
        f"{scheme}://127.0.0.1:{service['port']}",
        service_binding,
    )

    def before_backend(scope: ResourceScope):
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
                "model": binding["model"],
                "checkpoint_sha256": identity.checkpoint_sha256,
                "config_sha256": identity.config_sha256,
            },
        )
        return server

    def bind_service(server):
        nonlocal factory
        factory = policy_factory(
            binding,
            request,
            identity,
            f"{scheme}://{server.endpoint[0]}:{server.endpoint[1]}",
            service_binding,
        )

    write_json(
        output / "identity.json",
        {
            "evidence_tier": "non-formal-native-retrained-component-assembly",
            "source_request_sha256": options["request_sha256"],
            "source_binding_sha256": options["binding_sha256"],
            "service_binding_sha256": options["service_binding_sha256"],
            "loaded_content_sha256": loaded.content_sha256,
            "checkpoint_sha256": identity.checkpoint_sha256,
            "config_sha256": identity.config_sha256,
            "model": binding["model"],
            "action_execution_contract": options["action_execution_contract"],
            "success_predicate_id": loaded.run_spec.success_predicate_id,
            "formal_results_added": 0,
        },
    )

    def create_policy(scope: ResourceScope):
        return factory(scope)

    return components(
        options, output, request, loaded, identity, create_policy, before_backend,
        group_session=group_session,
        bind_service=bind_service,
    )
