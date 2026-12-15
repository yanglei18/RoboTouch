"""CPU contracts for the public native catalog and a real ACT adapter boundary."""

import inspect
import json
import subprocess
import sys
from dataclasses import MISSING, asdict, replace
from importlib import import_module
from pathlib import Path

import numpy as np
import pytest

from robotactile.adapter_config import ConfigField, NativeAdapterSpec
from robotactile.kernel.contracts import (
    ObservationRecord,
    SensorObservation,
    canonical_hash,
)
from robotactile.model_support.closed_loop.contracts import (
    ACTION_SPEC,
    ActionPlan,
    BackendSignal,
    PolicyEpisodeContext,
    PolicyExecution,
    PolicyIdentity,
)
from robotactile.model_support.closed_loop.interfaces import ClosedLoopPolicy
from robotactile.models import (
    NATIVE_ADAPTERS,
    decode_native_config,
    native_config_schema,
    native_registry,
)
from robotactile.registry import AdapterConfig


def identity() -> PolicyIdentity:
    return PolicyIdentity("cpu-act", "a" * 64, "b" * 64, ACTION_SPEC, False, True)


def config(name: str = "act", **parameters: object) -> AdapterConfig:
    return AdapterConfig.from_dict(
        name, {"identity": asdict(identity()), "parameters": parameters}
    )


@pytest.mark.parametrize("name", ["act", "n0_twam", "n0_vtla", "dream_tac", "ftp1"])
def test_builtin_schema_matches_constructor_defaults(name: str) -> None:
    spec = import_module(
        "robotactile.model_support.policies." + NATIVE_ADAPTERS[name]
    ).CONFIG
    signature = inspect.signature(spec.constructor)
    public = set(signature.parameters) - {"identity", "input_transform", spec.resource}
    assert set(spec.parameters) == public
    schema = native_config_schema(name)
    assert schema["resource"] == spec.resource
    assert schema["model"] == name
    assert schema["schema"] == "robotactile.native-config.v1"
    assert set(schema["identity_fields"]) == set(asdict(identity()))
    for field_name, field in spec.parameters.items():
        default = signature.parameters[field_name].default
        description = schema["parameters"][field_name]
        assert description["type"] == field.type
        assert description["required"] is (default is inspect.Parameter.empty)
        if default is inspect.Parameter.empty:
            assert field.default is MISSING
            assert "default" not in description
        else:
            assert field.default == default
            described = (
                field.describe_default(default) if field.describe_default else default
            )
            assert description["default"] == json.loads(json.dumps(described))
    json.dumps(schema, allow_nan=False)


def test_catalog_schema_and_decode_are_lazy_in_fresh_process() -> None:
    # A fresh interpreter avoids false passes caused by modules cached by other tests.
    script = r"""
import importlib.abc
import sys

class RejectHeavyImports(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, path=None, target=None):
        if fullname.split(".")[0] in {
            "torch", "jax", "tensorflow", "transformers", "isaaclab",
            "isaacsim", "omni", "dream_tac", "univtac", "ftp1",
        }:
            raise AssertionError("heavy external import: " + fullname)

sys.meta_path.insert(0, RejectHeavyImports())
from robotactile.models import native_config_schema, native_registry, decode_native_config
from robotactile.registry import AdapterConfig
from robotactile.model_support.closed_loop.contracts import ACTION_SPEC

def reject_runtime(*args, **kwargs):
    raise AssertionError("runtime started by config inspection")

sys.addaudithook(lambda event, args: reject_runtime() if event in {
    "subprocess.Popen", "os.system", "socket.connect"
} else None)
parameters = {
    "act": {"artifact_task": "lift_bottle", "profile": "vision_only"},
    "n0_twam": {"input_profile": {"profile_id": "cpu-test", "source_color_domain": "checkpoint_pil_decoded_rgb"}},
    "n0_vtla": {},
    "dream_tac": {"task_id": "lift_bottle", "instruction": "lift", "experiment_config": "test", "gripper_mapping": "unused-by-decode"},
    "ftp1": {"task_id": "lift_bottle"},
}
identity = dict(system_id="cpu", checkpoint_sha256="a" * 64, config_sha256="b" * 64,
                action_spec=ACTION_SPEC, consumes_tactile=False, supports_structural_absence=True)
registry = native_registry({name: reject_runtime for name in parameters})
assert set(registry.names()) == set(parameters)
for name, values in parameters.items():
    assert native_config_schema(name)["model"] == name
    _, decoded = decode_native_config(AdapterConfig.from_dict(name, dict(identity=identity, parameters=values)))
    assert set(decoded) == set(values)
"""
    result = subprocess.run(
        [sys.executable, "-c", script],
        cwd=Path(__file__).resolve().parents[1],
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert result.returncode == 0, result.stdout + result.stderr


def test_decode_preserves_json_hash_and_does_not_inject_defaults() -> None:
    cfg = config(
        "n0_twam",
        input_profile={
            "profile_id": "cpu-test",
            "source_color_domain": "checkpoint_pil_decoded_rgb",
        },
    )
    original_json, original_hash = cfg.options_json, canonical_hash(cfg)
    decoded_identity, decoded = decode_native_config(cfg)
    assert decoded_identity == identity()
    assert set(decoded) == {"input_profile"}
    assert decoded["input_profile"].profile_id == "cpu-test"
    assert (
        decoded["input_profile"].source_color_domain.value
        == "checkpoint_pil_decoded_rgb"
    )
    assert cfg.options_json == original_json
    assert canonical_hash(cfg) == original_hash
    assert (
        cfg.options["parameters"]["input_profile"]
        == json.loads(original_json)["parameters"]["input_profile"]
    )


def test_explicit_catalog_replaces_builtins_and_snapshots_inputs() -> None:
    calls = []

    def construct(
        *, identity: PolicyIdentity, resource: object, size: int = 3
    ) -> object:
        calls.append((identity, resource, size))
        return resource

    fields = {"size": ConfigField("int", 3)}
    spec = NativeAdapterSpec(construct, "resource", fields)
    resource = object()
    resources = {"custom": resource}
    adapters = {"custom": spec}
    registry = native_registry(resources, adapters=adapters)
    fields.clear()
    adapters.clear()
    resources["custom"] = object()
    assert registry.names() == ("custom",)
    assert registry.create(config("custom")) is resource
    assert calls == [(identity(), resource, 3)]
    assert set(spec.parameters) == {"size"}
    with pytest.raises(KeyError, match="unknown plugin"):
        registry.create(config("act"))
    with pytest.raises(ValueError, match="unknown native model"):
        native_config_schema("act", adapters={"custom": spec})
    with pytest.raises(ValueError, match="explicit runtime resource required"):
        native_registry({}, adapters={"custom": spec}).create(config("custom"))


@pytest.mark.parametrize(
    "reserved", ["identity", "input_transform", "runtime", "client_factory", "resource"]
)
def test_specs_reject_reserved_parameter_names(reserved: str) -> None:
    with pytest.raises(ValueError, match="cannot override"):
        NativeAdapterSpec(
            lambda **kwargs: None, "resource", {reserved: ConfigField("str")}
        )


@pytest.mark.parametrize(
    "parameters",
    [
        {},
        {"artifact_task": "lift_bottle"},
        {"artifact_task": "lift_bottle", "profile": "vision_only", "typo": 1},
        {
            "artifact_task": "lift_bottle",
            "profile": "vision_only",
            "runtime": "injected",
        },
    ],
)
def test_decode_rejects_missing_unknown_and_runtime_parameters(
    parameters: dict,
) -> None:
    with pytest.raises(ValueError, match="unknown=.*missing="):
        decode_native_config(config(**parameters))


@pytest.mark.parametrize(
    "options",
    [
        {},
        {"identity": {}, "parameters": {}, "module": "untrusted"},
        {"identity": [], "parameters": {}},
        {"identity": {}, "parameters": []},
        {
            "identity": {},
            "parameters": {"artifact_task": "lift_bottle", "profile": "vision_only"},
        },
    ],
)
def test_decode_rejects_invalid_envelopes_and_identity(options: dict) -> None:
    with pytest.raises(ValueError):
        decode_native_config(AdapterConfig.from_dict("act", options))


class FakeACTRuntime:
    """Only the external model is fake; preprocessing and lifecycle stay real."""

    def __init__(self) -> None:
        self.events: list[str] = []
        self.action = np.zeros((1, 8), dtype=np.float32)
        self.inputs: list[dict] = []

    def reset(self) -> None:
        self.events.append("reset")

    def get_action(self, observation: dict) -> np.ndarray:
        self.events.append("infer")
        self.inputs.append(observation)
        return self.action

    def close(self) -> None:
        self.events.append("close")


def observation(step: int = 0) -> ObservationRecord:
    return ObservationRecord(
        "episode",
        "lift_bottle",
        7,
        step,
        tuple(
            SensorObservation(
                slot, None, False, None, step, float(step), None, "frame", "calibration"
            )
            for slot in ("left", "right")
        ),
        {"top": np.zeros((4, 4, 3), dtype=np.uint8)},
        np.arange(8, dtype=np.float32),
    )


def context() -> PolicyEpisodeContext:
    return PolicyEpisodeContext("episode", "lift_bottle", 7, 8, "lift", ACTION_SPEC)


def act_policy(runtime: FakeACTRuntime) -> ClosedLoopPolicy:
    return native_registry({"act": runtime}).create(
        config(artifact_task="lift_bottle", profile="vision_only")
    )


def execution(plan: ActionPlan) -> PolicyExecution:
    return PolicyExecution(
        plan.sha256, plan.actions, (observation(1),), BackendSignal.RUNNING
    )


def test_real_act_lifecycle_and_preprocessing() -> None:
    runtime = FakeACTRuntime()
    policy = act_policy(runtime)
    assert isinstance(policy, ClosedLoopPolicy)
    assert runtime.events == []
    with pytest.raises(RuntimeError, match="requires reset"):
        policy.infer(observation())
    policy.reset(context())
    plan = policy.infer(observation())
    assert plan.action_spec == ACTION_SPEC and plan.source_step_index == 0
    assert plan.actions.shape == (1, 8) and not plan.actions.flags.writeable
    assert set(runtime.inputs[0]) == {"cam_high", "qpos"}
    assert runtime.inputs[0]["cam_high"].shape == (3, 256, 256)
    np.testing.assert_array_equal(runtime.inputs[0]["qpos"], observation().proprio)
    with pytest.raises(RuntimeError, match="completed commit"):
        policy.infer(observation())
    with pytest.raises(TypeError, match="exact PolicyExecution"):
        policy.commit(object())
    with pytest.raises(ValueError, match="pending action plan"):
        policy.commit(replace(execution(plan), action_plan_sha256="c" * 64))
    with pytest.raises(ValueError, match="executed actions"):
        policy.commit(
            replace(execution(plan), executed_actions=np.ones((1, 8), dtype=np.float32))
        )
    policy.commit(execution(plan))
    with pytest.raises(RuntimeError, match="pending inference"):
        policy.commit(execution(plan))
    policy.infer(observation(1))
    policy.abort("test_abort")
    with pytest.raises(RuntimeError):
        policy.infer(observation(2))
    with pytest.raises(RuntimeError):
        policy.commit(execution(plan))
    policy.reset(context())
    policy.infer(observation())
    policy.close()
    policy.close()
    policy.abort("after_close")
    with pytest.raises(RuntimeError, match="cannot reset"):
        policy.reset(context())
    with pytest.raises(RuntimeError):
        policy.infer(observation())
    assert runtime.events == ["reset", "infer", "infer", "reset", "infer", "close"]


@pytest.mark.parametrize(
    "bad_action,error",
    [
        (np.zeros((2, 8), dtype=np.float32), ValueError),
        (np.zeros((1, 8), dtype=np.float64), TypeError),
        (np.full((1, 8), np.nan, dtype=np.float32), ValueError),
        ([[0.0] * 8], TypeError),
    ],
)
def test_real_act_bad_outputs_abort_until_reset(
    bad_action: object, error: type
) -> None:
    runtime = FakeACTRuntime()
    runtime.action = bad_action
    policy = act_policy(runtime)
    policy.reset(context())
    with pytest.raises(error):
        policy.infer(observation())
    with pytest.raises(RuntimeError):
        policy.infer(observation())
    runtime.action = np.zeros((1, 8), dtype=np.float32)
    policy.reset(context())
    assert isinstance(policy.infer(observation()), ActionPlan)
    policy.close()


@pytest.mark.parametrize(
    "actions,error",
    [
        (np.zeros((0, 8), dtype=np.float32), ValueError),
        (np.zeros((1, 7), dtype=np.float32), ValueError),
        (np.zeros((1, 8), dtype=np.int32), TypeError),
        (np.full((1, 8), np.inf, dtype=np.float32), ValueError),
    ],
)
def test_action_plan_rejects_invalid_action_arrays(
    actions: np.ndarray, error: type
) -> None:
    with pytest.raises(error):
        ActionPlan(ACTION_SPEC, 0, actions)


def test_action_and_execution_contracts_are_owned_immutable_snapshots() -> None:
    actions = np.zeros((1, 8), dtype=np.float32)
    plan = ActionPlan(ACTION_SPEC, 0, actions)
    digest = plan.sha256
    actions[:] = 1
    assert plan.sha256 == digest
    assert not plan.actions.any()
    with pytest.raises(ValueError):
        plan.actions[0, 0] = 2
    trace = execution(plan)
    assert not trace.executed_actions.flags.writeable
    with pytest.raises(ValueError, match="number of delivered observations"):
        replace(trace, delivered_observations=())
    with pytest.raises(TypeError, match="exact ObservationRecord"):
        replace(trace, delivered_observations=(object(),))
    with pytest.raises(ValueError, match="SHA256"):
        replace(trace, action_plan_sha256="not-a-hash")
    with pytest.raises(ValueError):
        replace(plan, action_spec="unknown")
    with pytest.raises(ValueError, match="non-negative"):
        replace(plan, source_step_index=-1)
