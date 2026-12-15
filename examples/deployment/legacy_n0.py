"""Optional released N0/Isaac qualification glue, not a benchmark runner.

Requires the selected external model/simulator environments, not the old project.
N0 service/policy assembly only; simulator details live in the package integration.
No fault configuration, campaign, accepted artifact or scientific limit is edited.
"""

from __future__ import annotations

import os
from dataclasses import replace
from pathlib import Path

from legacy_univtac import components, load_request

import robotactile
from robotactile.artifacts import read_json, write_json
from robotactile.compat import validate_n0_request
from robotactile.kernel.rest_references import RestReferenceBundle
from robotactile.model_support.execution.contracts import N0ObservedTactileMode
from robotactile.model_support.n0_assets import load_n0_assets, server_environment
from robotactile.model_support.n0_normalization import (
    LEGACY_NORMALIZATION,
    validate_normalization_selection,
    verify_normalization_source,
)
from robotactile.model_support.n0_server import server_command
from robotactile.model_support.policies.n0_input_profile import (
    N0_LIVE_UNIVTAC_INPUT_PROFILE,
)
from robotactile.model_support.policies.n0_official import OfficialN0Policy
from robotactile.model_support.policies.tactile_availability import (
    TactileAvailabilityMode,
    ZeroFillTactilePolicy,
)
from robotactile.model_support.transport.n0_input_evidence import EvidenceN0RPC
from robotactile.model_support.transport.n0_official import (
    OfficialN0Client,
    load_official_n0_rpc,
)
from robotactile.observation_archive import rest_reference_from_dict
from robotactile.runtime import isolated_environment, start_local_service


def create(options: dict, output: Path, *, group_session=None) -> dict:
    """Return kwargs for the shared engine, never a second episode loop."""
    normalization_revision = options.get("normalization_revision", LEGACY_NORMALIZATION)
    normalization_source = options.get("normalization_source")
    validate_normalization_selection(
        normalization_revision, normalization_source, require_source=True
    )
    task_evidence = options.get("task_evidence", False)
    if type(task_evidence) is not bool:
        raise ValueError("task_evidence must be a bool")
    retain_observations = options.get("retain_observations", False)
    if type(retain_observations) is not bool:
        raise ValueError("retain_observations must be a bool")
    evidence = options.get("input_evidence")
    if evidence is not None and (
        not isinstance(evidence, dict)
        or set(evidence) != {"raw_query_limit"}
        or type(evidence["raw_query_limit"]) is not int
        or evidence["raw_query_limit"] < 0
    ):
        raise ValueError("input_evidence requires a nonnegative raw_query_limit")
    request, loaded, identity = load_request(options, output)
    source_root = Path(options["source_root"]).absolute()
    manifest = load_n0_assets(
        Path(options["integration_config"]), source_root=source_root
    )
    validate_n0_request(request, manifest)
    if normalization_source is not None:
        verify_normalization_source(
            source_root / "n0_twam/n0_twam_server.py", normalization_source
        )
    if Path(options["model_root"]).resolve() != Path(manifest["bundle_root"]).resolve():
        raise ValueError("model_root must match the verified N0 bundle_root")
    write_json(
        output / "identity.json",
        {
            "evidence_tier": "non-formal-clean-integration-qualification",
            "source_request_sha256": options["request_sha256"],
            "loaded_content_sha256": loaded.content_sha256,
            "checkpoint_sha256": identity.checkpoint_sha256,
            "config_sha256": identity.config_sha256,
            "source_root": str(source_root),
            "source_commit": manifest["external_commit"],
            "action_execution_contract": options["action_execution_contract"],
            "success_predicate_id": loaded.run_spec.success_predicate_id,
            "formal_results_added": 0,
            "input_evidence": evidence,
            "task_evidence": task_evidence,
            "retain_observations": retain_observations,
            "normalization_revision": normalization_revision,
            "normalization_source": normalization_source,
        },
    )

    service_endpoint = None

    def before_backend(scope):
        env = server_environment(
            manifest,
            save_root=output / "server-dumps",
            inherited=dict(os.environ),
        )
        # Unlike the legacy outer supervisor, this factory runs inside Isaac.
        # N0 must import its own runtime and explicit source, not Isaac packages.
        env = isolated_environment(
            env,
            pythonpath=(
                str(Path(robotactile.__file__).resolve().parent.parent),
                str(source_root),
            ),
        )

        def command(port):
            return server_command(
                python=Path(options["n0_python"]),
                port=port,
                save_root=output / "server-dumps",
                raw_query_limit=evidence["raw_query_limit"]
                if evidence is not None
                else None,
                normalization_revision=normalization_revision,
                normalization_source=normalization_source,
            )

        server = start_local_service(
            scope,
            command=[options["n0_python"]],
            command_factory=command,
            environment=env,
            cwd=str(source_root),
            log=output / "server.log",
            port=0,
            startup_s=options["server_startup_s"],
            attempt_id=str(output.absolute()),
            expected_metadata={
                "model": "n0",
                "checkpoint_sha256": identity.checkpoint_sha256,
                "config_sha256": identity.config_sha256,
            },
        )
        return server

    def bind_service(server):
        nonlocal service_endpoint
        service_endpoint = server.endpoint

    def policy_factory(scope):
        def client_factory():
            if service_endpoint is None:
                raise RuntimeError("owned N0 service has not started")
            rpc = scope.own(
                load_official_n0_rpc(
                    source_root=source_root,
                    host="127.0.0.1",
                    port=service_endpoint[1],
                )
            )
            return OfficialN0Client(
                EvidenceN0RPC(rpc) if evidence is not None else rpc,
                action_per_frame=request.n0_action_per_frame,
            )

        wrap_zero = (
            TactileAvailabilityMode(request.tactile_availability_mode)
            is TactileAvailabilityMode.ZERO_FILL
        )
        inner_identity = (
            replace(identity, supports_structural_absence=False)
            if wrap_zero
            else identity
        )
        policy = OfficialN0Policy(
            inner_identity,
            client_factory,
            input_profile=N0_LIVE_UNIVTAC_INPUT_PROFILE,
            action_per_frame=request.n0_action_per_frame,
            observed_tactile_mode=N0ObservedTactileMode(
                request.n0_observed_tactile_mode.value
            ),
        )
        return (
            ZeroFillTactilePolicy(identity, policy, request.tactile_zero_shape)
            if wrap_zero
            else policy
        )

    return components(
        options,
        output,
        request,
        loaded,
        identity,
        policy_factory,
        before_backend,
        group_session=group_session,
        bind_service=bind_service,
    )


def references(options: dict) -> RestReferenceBundle:
    """Load the original frozen bundle; ComponentRuntime checks its frozen hash."""
    bundle = rest_reference_from_dict(
        read_json(Path(options["path"]), max_bytes=32 * 1024 * 1024)
    )
    if bundle is None:
        raise ValueError("frozen rest reference bundle required")
    return bundle
