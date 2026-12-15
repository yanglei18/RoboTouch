"""Local preparation guards, with fleet schema validation isolated by a spy."""

import importlib.util
import json
from argparse import Namespace
from pathlib import Path, PurePosixPath
from types import ModuleType

import pytest


@pytest.fixture
def preparation() -> ModuleType:
    source = (
        Path(__file__).resolve().parents[1]
        / "examples/deployment/prepare_noise_batch.py"
    )
    spec = importlib.util.spec_from_file_location("prepare_noise_batch_test", source)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize("selection", ["preferred", "legacy", "explicit"])
def test_fleet_selection_validates_selected_file_and_preserves_inputs(
    preparation: ModuleType,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    selection: str,
) -> None:
    queue = {"contexts": [], "test_identity": "same-queue"}
    names = ["fleet-controller-resume.json", "explicit.json"]
    if selection != "legacy":
        names.append("fleet.json")
    for name in names:
        (tmp_path / name).write_text(json.dumps({"queue": queue, "selected": name}))
    before = {name: (tmp_path / name).read_bytes() for name in names}
    validations = []
    # This test covers dispatch and queue identity, not the full fleet schema.
    monkeypatch.setattr(preparation, "validate_fleet", validations.append)
    explicit = tmp_path / "explicit.json" if selection == "explicit" else None
    result = preparation.load_template_fleet(tmp_path, queue, explicit)
    expected = {
        "preferred": "fleet.json",
        "legacy": "fleet-controller-resume.json",
        "explicit": "explicit.json",
    }[selection]
    assert result["selected"] == expected
    assert validations == [result]
    assert {name: (tmp_path / name).read_bytes() for name in names} == before


def test_fleet_queue_mismatch_is_rejected_after_validation(
    preparation: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fleet = {"queue": {"identity": "old"}}
    (tmp_path / "fleet.json").write_text(json.dumps(fleet))
    validations = []
    monkeypatch.setattr(preparation, "validate_fleet", validations.append)
    with pytest.raises(ValueError, match="does not match"):
        preparation.load_template_fleet(tmp_path, {"identity": "different"})
    assert validations == [fleet]


def test_invalid_preferred_fleet_does_not_fall_back(
    preparation: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for name in ("fleet.json", "fleet-controller-resume.json"):
        (tmp_path / name).write_text(json.dumps({"queue": {}}))

    def reject_schema(fleet: dict) -> None:
        raise ValueError("invalid fleet schema")

    monkeypatch.setattr(preparation, "validate_fleet", reject_schema)
    with pytest.raises(ValueError, match="invalid fleet schema"):
        preparation.load_template_fleet(tmp_path, {})


@pytest.mark.parametrize(
    "previous",
    [
        "s5_index0_availability_v1",
        "s5_index0_availability_v2",
        "s5_index5_availability_v1",
    ],
)
def test_system_id_replaces_only_terminal_known_suffix(
    preparation: ModuleType, previous: str
) -> None:
    target = "s5_index0_availability_v2"
    base = "model-s5_index5_availability_v1-middle"
    assert (
        preparation.availability_system_id(base + "-" + previous, target)
        == base + "-" + target
    )
    assert (
        preparation.availability_system_id("model-" + previous, previous)
        == "model-" + previous
    )
    assert preparation.availability_system_id(base, target) == base + "-" + target


@pytest.mark.parametrize(
    "change, message",
    [
        ({"seed_start": -1}, "seed-start"),
        ({"test_rollouts": 0}, "test-rollouts"),
        ({"port": 0}, "coordinator port"),
        ({"port": 65536}, "coordinator port"),
    ],
)
def test_invalid_preparation_arguments_fail_before_output_creation(
    preparation: ModuleType, tmp_path: Path, change: dict, message: str
) -> None:
    args = Namespace(
        **(
            {
                "output": tmp_path / "new-lineage",
                "seed_start": 0,
                "test_rollouts": 2,
                "port": 28000,
            }
            | change
        )
    )
    with pytest.raises(ValueError, match=message):
        preparation.prepare(args)
    assert not args.output.exists()
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize(
    "value",
    [
        None,
        "",
        "/",
        "relative",
        "~/runs",
        "C:\\runs",
        "//host/runs",
        "/srv/../runs",
        "/srv/./runs",
        "/srv//runs",
        "/srv/runs/",
        "/srv/\nruns",
        "/srv/\x00runs",
    ],
)
def test_remote_directory_rejects_ambiguous_or_machine_local_paths(preparation, value):
    with pytest.raises(ValueError, match="POSIX"):
        preparation.remote_directory(value)


def test_remote_directory_is_posix_not_resolved_on_local_machine(preparation):
    value = "/srv/experiment data/outputs"
    assert preparation.remote_directory(value) == PurePosixPath(value)
    assert preparation.remote_directory(PurePosixPath(value)) == PurePosixPath(value)


def cli_arguments():
    return [
        "--template",
        "template",
        "--inputs",
        "inputs.json",
        "--contract",
        "contract.json",
        "--model-identities",
        "models.json",
        "--output",
        "batch",
        "--seed-start",
        "123",
        "--test-rollouts",
        "10",
        "--port",
        "28000",
    ]


@pytest.mark.parametrize(
    "missing", ["--remote-outputs", "--remote-source-root", "--remote-state-root"]
)
def test_remote_roots_are_required_without_personal_defaults(preparation, missing):
    args = cli_arguments()
    for option in ("--remote-outputs", "--remote-source-root", "--remote-state-root"):
        if option != missing:
            args.extend([option, "/srv/robotactile/" + option.removeprefix("--")])
    with pytest.raises(SystemExit) as error:
        preparation.build_parser().parse_args(args)
    assert error.value.code == 2


def test_remote_roots_and_jump_exemptions_are_explicit(preparation):
    args = cli_arguments()
    for option in ("--remote-outputs", "--remote-source-root", "--remote-state-root"):
        args.extend([option, "/srv/robotactile/" + option.removeprefix("--")])
    args.extend(
        [
            "--proxy-jump",
            "jump.example",
            "--proxy-jump-exclude-node",
            "gateway",
            "--proxy-jump-exclude-node",
            "direct",
        ]
    )
    parsed = preparation.build_parser().parse_args(args)
    assert parsed.remote_outputs == PurePosixPath("/srv/robotactile/remote-outputs")
    assert parsed.proxy_jump_exclude_node == ["gateway", "direct"]


@pytest.mark.parametrize(
    "option", ["remote_outputs", "remote_source_root", "remote_state_root"]
)
def test_programmatic_bad_remote_root_fails_before_output_creation(
    preparation, tmp_path, option
):
    template = tmp_path / "template"
    template.mkdir()
    (template / "queue.json").write_text(
        json.dumps(
            {
                "contexts": [{"protocol": {"tasks": ["lift_bottle"]}}],
                "nodes": {"gateway": {}},
            }
        )
    )
    values = dict(
        output=tmp_path / "new-lineage",
        template=template,
        seed_start=0,
        test_rollouts=2,
        port=28000,
        remote_outputs="/srv/outputs",
        remote_source_root="/srv/source",
        remote_state_root="/srv/state",
        proxy_jump=None,
    )
    values[option] = "relative"
    with pytest.raises(ValueError, match="POSIX"):
        preparation.prepare(Namespace(**values))
    assert not values["output"].exists()
    assert list(tmp_path.iterdir()) == [template]


@pytest.mark.parametrize(
    "excluded, jump, message",
    [
        (["missing"], "jump.example", "template node"),
        (["gateway"], None, "requires --proxy-jump"),
    ],
)
def test_jump_exemptions_fail_closed_before_lineage_creation(
    preparation, tmp_path, excluded, jump, message
):
    template = tmp_path / "template"
    template.mkdir()
    (template / "queue.json").write_text(
        json.dumps(
            {
                "contexts": [{"protocol": {"tasks": ["lift_bottle"]}}],
                "nodes": {"gateway": {}},
            }
        )
    )
    args = Namespace(
        output=tmp_path / "new-lineage",
        template=template,
        seed_start=0,
        test_rollouts=2,
        port=28000,
        remote_outputs="/srv/outputs",
        remote_source_root="/srv/source",
        remote_state_root="/srv/state",
        proxy_jump=jump,
        proxy_jump_exclude_node=excluded,
    )
    with pytest.raises(ValueError, match=message):
        preparation.prepare(args)
    assert not args.output.exists()


def test_service_port_overflow_fails_before_output_creation(
    preparation: ModuleType, tmp_path: Path
) -> None:
    template = tmp_path / "template"
    template.mkdir()
    (template / "queue.json").write_text(
        json.dumps({"contexts": [{"protocol": {"tasks": ["lift_bottle"]}}]})
    )
    args = Namespace(
        output=tmp_path / "new-lineage",
        template=template,
        seed_start=0,
        test_rollouts=2,
        port=65435,
    )
    with pytest.raises(ValueError, match="service ports exceed"):
        preparation.prepare(args)
    assert not args.output.exists()


def test_historical_runs_symlink_output_is_rejected_without_writes(
    preparation: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo, historical = tmp_path / "repo", tmp_path / "historical"
    repo.mkdir()
    historical.mkdir()
    sentinel = historical / "accepted.json"
    sentinel.write_text('{"accepted": true}\n')
    (repo / "runs").symlink_to(historical, target_is_directory=True)
    monkeypatch.setattr(
        preparation,
        "__file__",
        str(repo / "examples/deployment/prepare_noise_batch.py"),
    )
    args = Namespace(output=repo / "runs" / "new-lineage")
    with pytest.raises(ValueError, match="historical runs symlink"):
        preparation.prepare(args)
    assert list(historical.iterdir()) == [sentinel]
    assert sentinel.read_text() == '{"accepted": true}\n'
    assert not args.output.exists()


@pytest.mark.parametrize("revision", [None, "legacy_chunk_max_v0"])
def test_response_v2_requires_explicit_fixed_revision(preparation, revision):
    contract = {"live_conditions": [{"registry": "optical_raw_response_v2"}]}
    with pytest.raises(ValueError, match="requires explicit --normalization-revision uint8_fixed_255_v1"):
        preparation.batch_normalization_options(
            Namespace(normalization_revision=revision), contract
        )


def test_fixed_revision_requires_independent_source_pin(preparation, tmp_path):
    contract = {"live_conditions": [{"registry": "optical_raw_response_v2"}]}
    args = Namespace(normalization_revision="uint8_fixed_255_v1")
    with pytest.raises(ValueError, match="independently pinned"):
        preparation.batch_normalization_options(args, contract)
    descriptor = tmp_path / "source-pin.json"
    pin = {
        "path": "/srv/new-independent-native/server.py",
        "sha256": "a" * 64,
        "base_sha256": "b" * 64,
    }
    descriptor.write_text(json.dumps(pin))
    args.normalization_source = descriptor
    result = preparation.batch_normalization_options(args, contract)
    assert result == {
        "normalization_revision": "uint8_fixed_255_v1",
        "normalization_source": pin,
    }
    args.normalization_revision = "legacy_chunk_max_v0"
    with pytest.raises(ValueError):
        preparation.batch_normalization_options(args, {"live_conditions": []})
    assert preparation.batch_normalization_options(
        Namespace(), {"live_conditions": []}
    ) == {"normalization_revision": "legacy_chunk_max_v0", "normalization_source": None}
