"""CPU infrastructure checks; no GPU, model, rendering or rollout evidence."""

import os
from copy import deepcopy
from dataclasses import asdict, replace
from types import SimpleNamespace

import pytest

from robotactile import _container_guardian as guardian
from robotactile.artifacts import read_json, write_json
from robotactile.execution_identity import ExecutionIdentity
from robotactile.protocol import GroupKey, content_hash
from robotactile.results import ExecutionBinding, ExecutionOwner
from robotactile.runtime import PythonRuntime

UUID = "GPU-12345678-1234-1234-1234-123456789abc"
OTHER_UUID = "GPU-12345678-1234-1234-1234-123456789def"


def inventory(*rows):
    return "<nvidia_smi_log>" + "".join(
        f"<gpu><uuid>{uuid}</uuid><minor_number>{minor}</minor_number></gpu>"
        for uuid, minor in rows
    ) + "</nvidia_smi_log>"


@pytest.fixture
def rig(tmp_path, monkeypatch):
    state = tmp_path / "executor"
    state.mkdir(mode=0o700)
    root = state / "attempt"
    root.mkdir(mode=0o700)
    home = tmp_path / "original-home"
    home.mkdir(mode=0o700)
    (home / ".cache").mkdir()
    (home / ".cache" / "model.bin").write_bytes(b"original-model")
    (home / ".config").mkdir()
    (home / ".nv").mkdir()
    (home / ".nv" / "ComputeCache").mkdir()
    (home / ".nv" / "nvidia-application-profiles-rc").write_text("original-profile")
    (home / ".nv" / "nvidia-application-profiles-rc.d").mkdir()
    (home / ".config" / "settings.json").write_text("original-settings")
    identity = ExecutionIdentity(os.geteuid(), os.getegid(), (), str(home), "fixture", "current")
    binding = ExecutionBinding(GroupKey("a" * 64, "fixture", "fixture", 0),
                               "campaign-20261013-seed0", "11673", 7, "/usr/bin/python3",
                               str(tmp_path / "output"), "b" * 64, "c" * 64, "d" * 64)
    owner = ExecutionOwner(binding.sha256, "11673", "boot", UUID, 1, "unit", "e" * 64)
    request = tmp_path / "request.json"
    write_json(request, {"schema": "robotactile.worker-request.v1", "binding": asdict(binding),
                         "owner_sha256": owner.sha256})
    manifest = {"owner": asdict(owner), "owner_sha256": owner.sha256,
                "recipe": {"argv": ["/usr/bin/env", "XDG_CACHE_HOME=/original-scratch/cache",
                                     "/usr/bin/python3", "-m", "robotactile.worker", "--request", str(request)]}}
    config = {"schema": "robotactile.guardian-graphics-profile.v1", "node_id": "11673",
              "campaign_attempt_prefix": "campaign-20261013-", "source_home": str(home)}
    config_path = state / "graphics-profile.json"
    calls = []

    def query(argv, **kwargs):
        calls.append((argv, kwargs))
        return SimpleNamespace(stdout=inventory((OTHER_UUID, 0), (UUID, 7)))

    monkeypatch.setattr(guardian.subprocess, "run", query)
    return SimpleNamespace(root=root, home=home, identity=identity, manifest=manifest,
                           config=config, config_path=config_path, calls=calls, request=request)


def enable(rig):
    write_json(rig.config_path, rig.config)


def probe_manifest(*, functional=False):
    nonce = "a" * 32
    owner = ExecutionOwner(content_hash(nonce), "container-probe", "boot", UUID,
                           1, "probe-" + nonce, "e" * 64)
    recipe = PythonRuntime(python="/usr/bin/python3", pythonpath=("/frozen/probe",)).recipe(
        "robotactile.linux_executor", ("probe", UUID) + (("--functional",) if functional else ()),
        workspace=None,
    )
    return {"owner": asdict(owner), "owner_sha256": owner.sha256,
            "recipe": {**asdict(recipe), "argv": list(recipe.argv)}}


@pytest.mark.parametrize("functional", [False, True])
@pytest.mark.parametrize("opt_in", [False, True])
def test_original_container_health_probe_never_uses_worker_graphics_view(rig, functional, opt_in):
    if opt_in:
        enable(rig)
    manifest = probe_manifest(functional=functional)
    original = deepcopy(manifest)
    environment = dict(os.environ)
    assert guardian._graphics_environment(rig.root, manifest, rig.identity) == {}
    assert manifest == original
    assert os.environ == environment
    assert rig.calls == []
    assert list(rig.root.iterdir()) == []


@pytest.mark.parametrize("damage", ["hash", "nonce", "binding", "generation", "uuid", "module", "worker", "argument", "request", "cwd", "env_prefix", "python"])
def test_probe_label_cannot_bypass_worker_graphics_contract(rig, damage):
    enable(rig)
    manifest = probe_manifest()
    argv = manifest["recipe"]["argv"]
    module = argv.index("-m")
    if damage == "hash":
        manifest["owner_sha256"] = "f" * 64
    elif damage in {"nonce", "binding", "generation", "uuid"}:
        values = {"nonce": {"unit_name": "probe-untrusted"}, "binding": {"binding_sha256": "f" * 64},
                  "generation": {"generation": 2}, "uuid": {"gpu_uuid": OTHER_UUID}}
        owner = ExecutionOwner.from_dict({**manifest["owner"], **values[damage]})
        manifest.update(owner=asdict(owner), owner_sha256=owner.sha256)
    elif damage in {"module", "worker"}:
        argv[module + 1] = "other.module" if damage == "module" else "robotactile.worker"
    elif damage == "argument":
        argv.append("--other")
    elif damage == "request":
        argv.extend(("--request", str(rig.request)))
    elif damage == "cwd":
        manifest["recipe"]["working_directory"] = "/other"
    elif damage == "env_prefix":
        argv[0] = "/bin/sh"
    elif damage == "python":
        argv[module - 1] = "python"
    with pytest.raises(ValueError):
        guardian._graphics_environment(rig.root, manifest, rig.identity)
    assert rig.calls == []
    assert list(rig.root.iterdir()) == []


def test_production_node_with_probe_command_still_requires_worker_binding(rig):
    enable(rig)
    manifest = probe_manifest()
    manifest.update(owner=rig.manifest["owner"], owner_sha256=rig.manifest["owner_sha256"])
    with pytest.raises(ValueError, match="original worker request"):
        guardian._graphics_environment(rig.root, manifest, rig.identity)
    assert rig.calls == []


def test_default_unchanged_without_opt_in(rig):
    original = deepcopy(rig.manifest)
    assert guardian._graphics_environment(rig.root, rig.manifest, rig.identity) == {}
    assert list(rig.root.iterdir()) == []
    assert rig.calls == []
    assert rig.manifest == original


@pytest.mark.parametrize("minor", [0, 6, 7])
def test_uuid_minor_mapping_private_view_receipt_and_original_paths(rig, monkeypatch, minor):
    enable(rig)
    monkeypatch.setattr(guardian.subprocess, "run", lambda *a, **k: SimpleNamespace(
        stdout=inventory((OTHER_UUID, 2), (UUID, minor))))
    original_manifest = deepcopy(rig.manifest)
    original_environment = dict(os.environ)
    original_entries = set(rig.home.iterdir())
    environment = guardian._graphics_environment(rig.root, rig.manifest, rig.identity)
    view = rig.root / "graphics-home"
    assert environment == {"HOME": str(view), "__GL_APPLICATION_PROFILE": "1"}
    assert view.stat().st_mode & 0o777 == 0o700
    assert (view / ".nv").stat().st_mode & 0o777 == 0o700
    assert os.readlink(view / ".cache") == str(rig.home / ".cache")
    assert os.readlink(view / ".config") == str(rig.home / ".config")
    assert os.readlink(view / ".nv" / "ComputeCache") == str(rig.home / ".nv" / "ComputeCache")
    assert (view / ".cache" / "model.bin").resolve() == rig.home / ".cache" / "model.bin"
    assert (rig.home / ".nv" / "nvidia-application-profiles-rc").read_text() == "original-profile"
    profile_path = view / ".nv" / "nvidia-application-profiles-rc"
    assert not profile_path.is_symlink()
    assert profile_path.stat().st_mode & 0o777 == 0o600
    profile = read_json(profile_path)
    assert profile["profiles"][0]["settings"] == ["EGLVisibleDGPUDevices", 1 << minor]
    assert os.readlink(view / ".nv" / "nvidia-application-profiles-rc.d") == str(
        rig.home / ".nv" / "nvidia-application-profiles-rc.d")
    receipt = read_json(rig.root / "graphics-profile-receipt.json")
    assert receipt["gpu_uuid"] == UUID
    assert receipt["minor_number"] == minor
    assert receipt["source_home"] == str(rig.home)
    assert "No arbitrary HOME equivalence" in receipt["compatibility_boundary"]
    assert set(rig.home.iterdir()) == original_entries
    assert set(rig.root.parent.iterdir()) == {rig.root, rig.config_path}
    assert os.environ == original_environment
    assert rig.manifest == original_manifest


@pytest.mark.parametrize("damage", ["node", "home", "prefix", "schema", "unknown_field",
                                      "public", "symlink", "hardlink", "malformed", "oversize"])
def test_dirty_or_mismatched_config_fails_before_query_or_view(rig, tmp_path, damage):
    if damage == "node":
        rig.config["node_id"] = "other"
    elif damage == "home":
        rig.config["source_home"] = str(tmp_path / "different")
    elif damage == "prefix":
        rig.config["campaign_attempt_prefix"] = "other-campaign-"
    elif damage == "schema":
        rig.config["schema"] = "unknown"
    elif damage == "unknown_field":
        rig.config["enabled"] = True
    enable(rig)
    if damage == "public":
        rig.config_path.chmod(0o644)
    elif damage == "symlink":
        target = tmp_path / "moved-config.json"
        rig.config_path.rename(target)
        rig.config_path.symlink_to(target)
    elif damage == "hardlink":
        os.link(rig.config_path, tmp_path / "linked-config.json")
    elif damage == "malformed":
        rig.config_path.write_text("{")
    elif damage == "oversize":
        rig.config_path.write_bytes(b" " * 65537)
    with pytest.raises((ValueError, OSError)):
        guardian._graphics_environment(rig.root, rig.manifest, rig.identity)
    assert rig.calls == []
    assert list(rig.root.iterdir()) == []


@pytest.mark.parametrize("damage", ["owner_hash", "request_owner", "request_binding", "home_override", "short_uuid", "isolated_uid"])
def test_execution_identity_and_recipe_match_are_required(rig, damage):
    enable(rig)
    if damage == "owner_hash":
        rig.manifest["owner_sha256"] = "f" * 64
    elif damage in {"request_owner", "request_binding"}:
        request = read_json(rig.request)
        if damage == "request_owner":
            request["owner_sha256"] = "f" * 64
        else:
            request["binding"]["attempt_id"] = "campaign-20261013-different"
        write_json(rig.request, request, replace=True)
    elif damage == "home_override":
        rig.manifest["recipe"]["argv"].insert(1, "HOME=/other")
    elif damage == "short_uuid":
        owner = ExecutionOwner.from_dict({**rig.manifest["owner"], "gpu_uuid": "GPU-7"})
        rig.manifest.update(owner=asdict(owner), owner_sha256=owner.sha256)
    elif damage == "isolated_uid":
        rig.identity = replace(rig.identity, uid=12345, mode="isolated")
    with pytest.raises(ValueError):
        guardian._graphics_environment(rig.root, rig.manifest, rig.identity)
    assert rig.calls == []
    assert list(rig.root.iterdir()) == []


@pytest.mark.parametrize("output", [inventory((OTHER_UUID, 7)), inventory((UUID, 0), (UUID, 7)),
                                    inventory((UUID, "N/A")), inventory((UUID, 32)),
                                    "<nvidia_smi_log>",
                                    f"<nvidia_smi_log><gpu><uuid>{UUID}</uuid></gpu></nvidia_smi_log>"])
def test_gpu_lookup_requires_one_exact_uuid_and_supported_minor(rig, monkeypatch, output):
    enable(rig)
    monkeypatch.setattr(guardian.subprocess, "run", lambda *a, **k: SimpleNamespace(stdout=output))
    with pytest.raises(ValueError):
        guardian._graphics_environment(rig.root, rig.manifest, rig.identity)
    assert list(rig.root.iterdir()) == []


def test_existing_view_is_never_adopted_or_overwritten(rig):
    enable(rig)
    (rig.root / "graphics-home").symlink_to(rig.home)
    with pytest.raises(FileExistsError):
        guardian._graphics_environment(rig.root, rig.manifest, rig.identity)
    assert (rig.home / ".nv" / "nvidia-application-profiles-rc").read_text() == "original-profile"


def test_query_is_bounded_and_does_not_use_cuda_ordinal(rig):
    enable(rig)
    guardian._graphics_environment(rig.root, rig.manifest, rig.identity)
    argv, options = rig.calls[0]
    assert argv == ["/usr/bin/nvidia-smi", "-q", "-x"]
    assert options["timeout"] == 10
    assert options["check"] is True


@pytest.mark.parametrize("ordinal,minor", [(0, 6), (6, 0), (7, 1)])
def test_nonmonotonic_physical_minor_is_not_binding_gpu_ordinal(rig, monkeypatch, ordinal, minor):
    request = read_json(rig.request)
    binding = ExecutionBinding.from_dict({**request["binding"], "gpu": ordinal})
    owner = ExecutionOwner.from_dict({**rig.manifest["owner"], "binding_sha256": binding.sha256})
    rig.manifest.update(owner=asdict(owner), owner_sha256=owner.sha256)
    request.update(binding=asdict(binding), owner_sha256=owner.sha256)
    write_json(rig.request, request, replace=True)
    enable(rig)
    monkeypatch.setattr(guardian.subprocess, "run", lambda *a, **k: SimpleNamespace(
        stdout=inventory((OTHER_UUID, ordinal), (UUID, minor))))
    guardian._graphics_environment(rig.root, rig.manifest, rig.identity)
    receipt = read_json(rig.root / "graphics-profile-receipt.json")
    assert receipt["gpu_uuid"] == UUID
    assert receipt["minor_number"] == minor
    assert receipt["egl_visible_dgpu_mask"] == 1 << minor


def test_nonprivate_attempt_root_rejected_without_writes(rig):
    enable(rig)
    rig.root.chmod(0o755)
    with pytest.raises(ValueError, match="private owned"):
        guardian._graphics_environment(rig.root, rig.manifest, rig.identity)
    assert list(rig.root.iterdir()) == []
