"""Local deterministic onset coverage; no remote runtime or frozen input writes."""

import json
import runpy
import sys
from copy import deepcopy
from dataclasses import FrozenInstanceError
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from robotactile.cli import main
from robotactile.kernel.contracts import canonical_hash
from robotactile.kernel.fault_timing import resolve_start_index
from robotactile.kernel.fixtures import (
    make_synthetic_episode,
    make_synthetic_rest_references,
)
from robotactile.kernel.manifests import FaultManifest
from robotactile.kernel.optical.delivery import OpticalDelivery
from robotactile.kernel.runtime import apply_fault
from robotactile.noise_contract import materialize_noise_contract

PROTOCOLS = Path(__file__).resolve().parents[1] / "examples" / "protocols"
PROFILE = "s5_immediate_at_onset_v1"


def contract_at(start: int | list[int]) -> dict[str, Any]:
    index = start if isinstance(start, int) else 0
    contract = json.loads(
        (PROTOCOLS / f"s5_index{index}_availability_v1.json").read_text()
    )
    if isinstance(start, list):
        contract["fault_timing"]["start_index"] = start
    return contract


def materialization_inputs() -> dict[str, Any]:
    rest = make_synthetic_rest_references()
    return {
        "observation_horizon": 100,
        "sample_period_s": 0.05,
        "operator_seed": {
            c["label"]: 100 + i
            for i, c in enumerate(contract_at(0)["live_conditions"])
            if c["operator"]
        },
        "sensor_slots": ("left", "right"),
        "rest_reference_sha256": rest.sha256,
        "spatial_calibration": {
            "version": "frozen_contact_scar_v1",
            "source_sha256": "a" * 64,
            "slots": {
                slot: {
                    "center_xy": [0.5, 0.5],
                    "slope": 0.0,
                    "area_fractions": [0.3, 0.6, 0.85],
                }
                for slot in ("left", "right")
            },
        },
    }


def seed_for(start: int) -> int:
    return next(
        seed
        for seed in range(100)
        if resolve_start_index([0, 1], task="lift_bottle", seed=seed, stop=100) == start
    )


@pytest.mark.parametrize("start", [0, 5])
def test_scalar_onset_is_unchanged_without_sampling_context(start: int) -> None:
    assert resolve_start_index(start, stop=100) == start
    manifests = materialize_noise_contract(
        contract_at(start), **materialization_inputs()
    )
    assert {m.start_index for m in manifests.values() if m} == {start}
    f1 = manifests["F1-s5"]
    assert f1.parameters["rise_duration_frames"] == (1 if start == 0 else 6)
    assert f1.parameters.get("f1_temporal_profile") != PROFILE


def test_reproducible_task_seed_sampling_is_independent_of_horizon() -> None:
    by_task = {}
    for task in ("lift_bottle", "insert_HDMI"):
        results = []
        for seed in range(40):
            expected = (
                int(
                    canonical_hash(
                        {
                            "namespace": "robotactile.zero-one-onset.v1",
                            "task": task,
                            "seed": seed,
                        }
                    )[:16],
                    16,
                )
                % 2
            )
            actual = resolve_start_index([0, 1], task=task, seed=seed, stop=100)
            assert actual == expected
            assert resolve_start_index((0, 1), task=task, seed=seed, stop=2) == actual
            results.append(actual)
        assert set(results) == {0, 1}
        by_task[task] = results
    assert by_task["lift_bottle"] != by_task["insert_HDMI"]


@pytest.mark.parametrize(
    "start",
    [
        True,
        False,
        0.0,
        -1,
        100,
        [],
        [0],
        [1, 0],
        [0, 2],
        [0, 1, 1],
        [False, 1],
        [0, 1.0],
        "[0,1]",
        None,
    ],
)
def test_invalid_onsets_are_rejected(start: Any) -> None:
    with pytest.raises((TypeError, ValueError)):
        resolve_start_index(start, task="lift_bottle", seed=0, stop=100)


@pytest.mark.parametrize(
    "changes",
    [
        {"task": None},
        {"task": ""},
        {"task": 5},
        {"seed": None},
        {"seed": -1},
        {"seed": True},
        {"seed": 1.0},
        {"stop": 1},
        {"stop": 0},
        {"stop": True},
        {"stop": 100.0},
    ],
)
def test_random_onset_requires_valid_context_and_two_frames(changes: dict) -> None:
    kwargs = {"task": "lift_bottle", "seed": 0, "stop": 100} | changes
    with pytest.raises((TypeError, ValueError)):
        resolve_start_index([0, 1], **kwargs)


def test_random_compiler_requires_explicit_episode_context() -> None:
    with pytest.raises((TypeError, ValueError)):
        materialize_noise_contract(contract_at([0, 1]), **materialization_inputs())


@pytest.mark.parametrize("start", [0, 1])
def test_full_condition_cohort_is_paired_frozen_and_roundtrippable(start: int) -> None:
    contract, inputs = contract_at([0, 1]), materialization_inputs()
    before = deepcopy((contract, inputs))
    kwargs = inputs | {"onset_task": "lift_bottle", "onset_seed": seed_for(start)}
    manifests = materialize_noise_contract(contract, **kwargs)
    repeated = materialize_noise_contract(contract, **kwargs)
    assert (contract, inputs) == before
    assert len(manifests) == 15
    assert manifests["Clean"] is None
    for label, manifest in manifests.items():
        if manifest is None:
            continue
        assert manifest.start_index == start
        assert manifest.operator_seed == inputs["operator_seed"][label]
        assert manifest.sha256 == repeated[label].sha256
        assert FaultManifest.from_dict(manifest.to_dict()).sha256 == manifest.sha256
        with pytest.raises(FrozenInstanceError):
            manifest.start_index = 5
        with pytest.raises(TypeError):
            manifest.parameters["template_seed"] = 999
    assert manifests["F1-s5"].parameters["f1_temporal_profile"] == PROFILE
    assert manifests["F1-s5"].parameters["rise_duration_frames"] == 1
    for label in ("T1-s5", "T3-s5"):
        assert manifests[label].parameters["temporal_schedule"] == (
            "full_episode_v1" if start == 0 else "window_to_end_v1"
        )
    t2 = manifests["T2-s5"]
    assert t2.parameters["hold_duration_frames"] == 48
    assert t2.parameters.get("temporal_schedule") == (
        "fixed_duration_from_zero_v1" if start == 0 else None
    )
    assert t2.parameters["source_index_map"][48] == start + 48


def test_onset_one_f1_delivery_is_clean_then_immediate_registered_dose() -> None:
    inputs = materialization_inputs() | {"observation_horizon": 12}
    manifests = materialize_noise_contract(
        contract_at([0, 1]), onset_task="lift_bottle", onset_seed=seed_for(1), **inputs
    )
    manifest = manifests["F1-s5"]
    clean, rest = make_synthetic_episode(), make_synthetic_rest_references()
    result = apply_fault(clean, manifest, rest)
    assert result.validation.passed, result.validation.failures
    for index in (0, 1, 4, 11):
        for slot in ("left", "right"):
            original = clean[index].observation.sensor(slot).payload
            expected = (
                original
                if index == 0
                else np.rint(
                    np.clip(
                        original.astype(np.float64) / 255 * [0.04, 0.12, 0.30]
                        + [0, 0.01, -0.03],
                        0,
                        1,
                    )
                    * 255
                ).astype(np.uint8)
            )
            np.testing.assert_array_equal(
                result.records[index].observation.sensor(slot).payload, expected
            )
    old_profile = manifest.to_dict()
    old_profile["parameters"]["f1_temporal_profile"] = "s5_immediate_hold_v1"
    with pytest.raises(ValueError):
        FaultManifest.from_dict(old_profile)


@pytest.mark.parametrize("label", ["F5-s5", "F7-s5"])
def test_random_onset_does_not_remove_contact_gate(
    label: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    manifests = materialize_noise_contract(
        contract_at([0, 1]),
        onset_task="lift_bottle",
        onset_seed=seed_for(1),
        **(materialization_inputs() | {"observation_horizon": 12}),
    )
    clean = make_synthetic_episode()
    calls = []

    def record_transform(self, payload, slot, index, time_s, phase):
        calls.append((index, slot))
        return payload

    monkeypatch.setattr(OpticalDelivery, "_transform", record_transform)
    delivery = OpticalDelivery(manifests[label], make_synthetic_rest_references())
    records = [delivery.deliver(record) for record in clean]
    assert calls == [
        (index, slot) for index in range(3, 8) for slot in ("left", "right")
    ]
    for index in (0, 1, 2, 9, 10, 11):
        for slot in ("left", "right"):
            np.testing.assert_array_equal(
                records[index].observation.sensor(slot).payload,
                clean[index].observation.sensor(slot).payload,
            )


@pytest.mark.parametrize("start", [0, 5, [0, 1]])
def test_preparation_freezes_seed_variants_without_mutating_inputs(start: Any) -> None:
    helper = runpy.run_path(
        str(PROTOCOLS.parent / "deployment" / "prepare_noise_batch.py")
    )["noise_protocol_variants"]
    seeds = [seed_for(0), seed_for(1)]
    labels = [c["label"] for c in contract_at(0)["live_conditions"]]
    document = {
        "id": "local-test",
        "tasks": ["lift_bottle"],
        "seeds": seeds,
        "semantics": {
            "component_cases": [
                {"seed": seed, "options": {"model": "unchanged"}} for seed in seeds
            ],
            "condition_order_by_seed": {str(seed): labels for seed in seeds},
            "model_checkpoint_sha256": "b" * 64,
        },
    }
    contract, inputs = contract_at(start), materialization_inputs()
    originals = deepcopy((document, contract, inputs))
    variants = helper(document, contract, inputs)
    assert (document, contract, inputs) == originals
    assert variants == helper(document, contract, inputs)
    if isinstance(start, int):
        assert len(variants) == 1
        assert variants[0]["seeds"] == seeds
        assert (
            variants[0]["semantics"]["component_cases"]
            == document["semantics"]["component_cases"]
        )
        assert "fault_onset_sampling" not in variants[0]["semantics"]
        return
    assert len(variants) == 2
    for variant, seed in zip(variants, seeds, strict=True):
        assert variant["seeds"] == [seed]
        semantics = variant["semantics"]
        assert semantics["model_checkpoint_sha256"] == "b" * 64
        assert [case["seed"] for case in semantics["component_cases"]] == [seed]
        assert semantics["condition_order_by_seed"] == {str(seed): labels}
        onset = resolve_start_index([0, 1], task="lift_bottle", seed=seed, stop=100)
        assert semantics["fault_onset_sampling"] == {
            "mode": "uniform_zero_one_v1",
            "derivation": "robotactile.zero-one-onset.v1",
            "task": "lift_bottle",
            "seed": seed,
            "candidates": [0, 1],
            "start_index": onset,
        }
        expected = materialize_noise_contract(
            contract, onset_task="lift_bottle", onset_seed=seed, **inputs
        )
        assert semantics["manifests"] == {
            label: manifest.to_dict() if manifest else None
            for label, manifest in expected.items()
        }


def cli_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, contract: dict, inputs: dict
) -> tuple[Path, Path, Path]:
    contract_path, inputs_path, output_path = (
        tmp_path / "contract.json",
        tmp_path / "inputs.json",
        tmp_path / "output.json",
    )
    contract_path.write_text(json.dumps(contract))
    inputs_path.write_text(json.dumps(inputs))
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "robotactile-next",
            "noise-manifests",
            "--contract",
            str(contract_path),
            "--inputs",
            str(inputs_path),
            "--output",
            str(output_path),
        ],
    )
    return contract_path, inputs_path, output_path


@pytest.mark.parametrize("start", [0, 1])
def test_cli_random_metadata_matches_frozen_manifests(
    start: int,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture,
) -> None:
    contract = contract_at([0, 1])
    inputs = materialization_inputs() | {
        "onset_task": "lift_bottle",
        "onset_seed": seed_for(start),
    }
    contract_path, inputs_path, output = cli_files(
        tmp_path, monkeypatch, contract, inputs
    )
    before = (contract_path.read_bytes(), inputs_path.read_bytes())
    assert main() == 0
    receipt = json.loads(capsys.readouterr().out)
    assert receipt["conditions"] == 15
    data = json.loads(output.read_text())
    assert data["contract_sha256"] == canonical_hash(contract)
    assert data["fault_onset_sampling"] == {
        "mode": "uniform_zero_one_v1",
        "derivation": "robotactile.zero-one-onset.v1",
        "task": "lift_bottle",
        "seed": seed_for(start),
        "candidates": [0, 1],
        "start_index": start,
    }
    assert data["manifests"]["Clean"] is None
    for label, manifest in data["manifests"].items():
        if manifest is not None:
            assert manifest["start_index"] == start
            assert manifest["operator_seed"] == inputs["operator_seed"][label]
            assert FaultManifest.from_dict(manifest).to_dict() == manifest
    assert (contract_path.read_bytes(), inputs_path.read_bytes()) == before


@pytest.mark.parametrize("missing", ["onset_task", "onset_seed"])
def test_cli_missing_random_context_fails_before_writing(
    missing: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture,
) -> None:
    inputs = materialization_inputs() | {"onset_task": "lift_bottle", "onset_seed": 0}
    inputs.pop(missing)
    _, _, output = cli_files(tmp_path, monkeypatch, contract_at([0, 1]), inputs)
    with pytest.raises(SystemExit) as error:
        main()
    assert error.value.code == 2
    assert not output.exists()
    captured = capsys.readouterr()
    assert "error:" in captured.err
    assert not captured.out


@pytest.mark.parametrize("start", [0, 5])
def test_cli_fixed_contract_has_no_sampling_metadata(
    start: int, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    contract = contract_at(start)
    _, _, output = cli_files(tmp_path, monkeypatch, contract, materialization_inputs())
    assert main() == 0
    data = json.loads(output.read_text())
    assert set(data) == {"schema", "contract_sha256", "formal_profile", "manifests"}
    assert data["contract_sha256"] == canonical_hash(contract)
    assert {m["start_index"] for m in data["manifests"].values() if m} == {start}
