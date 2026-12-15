"""CPU conversion witnesses for action-boundary clocks; no model or simulator."""

from pathlib import Path
from typing import Any

import numpy as np
import pytest

from robotactile.integrations.univtac_backend.contracts import UniVTACBackendConfig
from robotactile.integrations.univtac_backend.conversion import convert_raw_observation
from robotactile.integrations.univtac_backend.observation import ContactPhaseState
from robotactile.integrations.univtac_requests.contracts import (
    ISAAC_DISABLE_HANG_DETECTOR_KIT_ARG,
    LivePolicyKind,
    LiveUniVTACRunRequest,
)
from robotactile.integrations.univtac_requests.loading import backend_config_for_request
from robotactile.integrations.univtac_requests.trials import Condition


def request_for_clock(
    path: Path, kind: LivePolicyKind, n0_action_per_frame: int
) -> LiveUniVTACRunRequest:
    """Valid request with synthetic content identities; no paths are opened."""
    external = kind is LivePolicyKind.N0
    return LiveUniVTACRunRequest(
        task_id="lift_bottle",
        condition=Condition.CLEAN,
        policy_kind=kind,
        base_system_id="clock-cpu-fixture",
        dataset_sha256="a" * 64,
        checkpoint_sha256="b" * 64,
        config_sha256="c" * 64,
        base_system_manifest_sha256=None,
        initial_seed=1,
        exogenous_seed=2,
        max_control_cycles=10,
        max_observation_steps=64,
        execute_action_steps=2 * n0_action_per_frame if external else 1,
        wall_timeout_s=30.0,
        upstream_root=path,
        runtime_dir=path,
        output_dir=None,
        fault_manifest_path=None,
        rest_references_path=None,
        matched_no_touch_system_id=None,
        matched_no_touch_artifact_path=None,
        act_device_name=None if external else "cpu",
        simulator_device=None,
        launcher_args=dict(
            headless=True,
            enable_cameras=True,
            kit_args=ISAAC_DISABLE_HANG_DETECTOR_KIT_ARG,
        ),
        n0_source_commit="d" * 40 if external else None,
        n0_normalizer_sha256="e" * 64 if external else None,
        n0_serve_bundle_sha256="f" * 64 if external else None,
        n0_prompt_manifest_sha256="a" * 64 if external else None,
        n0_action_per_frame=n0_action_per_frame,
        n0_prompt_override="Lift the bottle." if n0_action_per_frame == 4 else None,
    )


def raw_observation(config: UniVTACBackendConfig, native_step: int) -> dict[str, Any]:
    rgb = np.full(config.tactile_rgb_shape, 128, dtype=np.uint8)
    depth = np.full(
        config.tactile_depth_shape, config.aliases.far_plane_mm, dtype=np.float32
    )
    return {
        "step": native_step,
        "observation": {
            config.aliases.head_camera: {
                "rgb": np.full(config.head_shape, 120, dtype=np.uint8)
            },
            config.aliases.wrist_camera: {
                "rgb": np.full(config.wrist_shape, 121, dtype=np.uint8)
            },
        },
        "tactile": {
            alias: {config.aliases.tactile_payload: rgb, "depth": depth}
            for alias in (config.aliases.left_tactile, config.aliases.right_tactile)
        },
        "embodiment": {
            "joint": np.zeros(9, dtype=np.float32),
            "ee": np.array([0, 0, 0, 0, 0, 0, 1], dtype=np.float32),
        },
    }


@pytest.mark.parametrize(
    "kind,action_per_frame,hz,physics_steps",
    [
        pytest.param(LivePolicyKind.N0, 12, 60, 2, id="n0-training-60hz"),
        pytest.param(LivePolicyKind.N0, 4, 10, 12, id="n0-retrained-10hz"),
        pytest.param(LivePolicyKind.ACT, 12, 120, 1, id="official-act-120hz"),
    ],
)
def test_actual_converted_dense_record_clock(
    tmp_path: Path,
    kind: LivePolicyKind,
    action_per_frame: int,
    hz: int,
    physics_steps: int,
) -> None:
    request = request_for_clock(tmp_path, kind, action_per_frame)
    config = backend_config_for_request(request)
    assert config.physics_steps_per_action == physics_steps
    assert config.dense_observation_period_s == pytest.approx(1 / hz)
    # decimation describes the native runtime. It must not be multiplied into
    # physics_steps_per_action again when clocking one dense record.
    handshake = config.expected_handshake(config.canonical_joint_names)
    states = {slot: ContactPhaseState(False) for slot in ("left", "right")}
    observed = []
    for dense_step in (0, 1, 2, 37):
        native_step = 100 + dense_step * physics_steps
        converted = convert_raw_observation(
            raw_observation(config, native_step),
            config=config,
            handshake=handshake,
            phase_states=states,
            episode_id="clock-cpu-episode",
            task_id=request.task_id,
            initial_seed=request.initial_seed,
            benchmark_step=dense_step,
        )
        states = converted.phase_state_mapping()
        record = converted.record
        assert converted.native_step_id == native_step
        assert record.observation.step_index == dense_step
        for slot in ("left", "right"):
            sensor = record.observation.sensor(slot)
            provenance = record.provenance_for(slot)
            assert sensor.delivery_index == dense_step
            assert provenance.source_index == dense_step
            assert sensor.delivery_time_s == pytest.approx(dense_step / hz)
            assert provenance.source_time_s == pytest.approx(dense_step / hz)
            assert sensor.visible_source_time_s is None
        observed.append(record)
    for slot in ("left", "right"):
        source_times = np.array(
            [record.provenance_for(slot).source_time_s for record in observed]
        )
        delivery_times = np.array(
            [record.observation.sensor(slot).delivery_time_s for record in observed]
        )
        np.testing.assert_allclose(np.diff(source_times), np.array([1, 1, 35]) / hz)
        np.testing.assert_allclose(source_times, delivery_times)
        if hz == 60:
            assert source_times[1] != pytest.approx(1 / 120)
