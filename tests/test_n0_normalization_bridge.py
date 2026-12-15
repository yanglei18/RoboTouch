"""Bridge provenance and command forwarding, without a backend/model process."""

import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from test_n0_input_normalization import source_pair

from robotactile.model_support.n0_normalization import (
    LEGACY_NORMALIZATION,
    UINT8_NORMALIZATION,
)


@pytest.mark.parametrize("fixed", [False, True])
def test_bridge_retains_asset_validation_and_forwards_selection(
    tmp_path, monkeypatch, fixed
):
    deployment = Path(__file__).parents[1] / "examples/deployment"
    monkeypatch.syspath_prepend(str(deployment))
    spec = importlib.util.spec_from_file_location(
        "normalization_bridge_test", deployment / "legacy_n0.py"
    )
    bridge = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(bridge)
    original, _, pin = source_pair(tmp_path)
    output = tmp_path / "output"
    output.mkdir()
    model_root = tmp_path / "model"
    options = {
        "source_root": str(original.parent.parent),
        "model_root": str(model_root),
        "integration_config": str(tmp_path / "integration.json"),
        "request_sha256": "a" * 64,
        "action_execution_contract": "test",
        "n0_python": "/usr/bin/python",
        "server_startup_s": 30,
    }
    revision = UINT8_NORMALIZATION if fixed else LEGACY_NORMALIZATION
    if fixed:
        options.update(normalization_revision=revision, normalization_source=pin)
    loaded = SimpleNamespace(
        content_sha256="b" * 64, run_spec=SimpleNamespace(success_predicate_id="test")
    )
    identity = SimpleNamespace(checkpoint_sha256="c" * 64, config_sha256="d" * 64)
    request = object()
    monkeypatch.setattr(
        bridge, "load_request", lambda *args: (request, loaded, identity)
    )
    asset_checks = []

    def assets(path, *, source_root):
        asset_checks.append((path, source_root))
        return {"bundle_root": str(model_root), "external_commit": "original-commit"}

    monkeypatch.setattr(bridge, "load_n0_assets", assets)
    requests = []
    monkeypatch.setattr(
        bridge, "validate_n0_request", lambda *args: requests.append(args)
    )
    monkeypatch.setattr(bridge, "components", lambda *args, **kwargs: args[6])
    monkeypatch.setattr(bridge, "server_environment", lambda *args, **kwargs: {})
    commands = []

    def service(scope, **kwargs):
        commands.append(kwargs["command_factory"](1234))
        return "no-process-created"

    monkeypatch.setattr(bridge, "start_local_service", service)
    before_backend = bridge.create(options, output)
    assert asset_checks == [
        (Path(options["integration_config"]), original.parent.parent)
    ]
    assert requests[0][0] is request
    provenance = json.loads((output / "identity.json").read_text())
    assert provenance["normalization_revision"] == revision
    assert provenance["normalization_source"] == (pin if fixed else None)
    assert before_backend(object()) == "no-process-created"
    if fixed:
        assert commands[0][-4:-2] == ["--normalization-revision", revision]
        assert commands[0][-2] == "--normalization-source"
        assert json.loads(commands[0][-1]) == pin
    else:
        assert "--normalization-revision" not in commands[0]
        assert "--normalization-source" not in commands[0]
