"""Uint8 dark chunks must not switch domains when a streaming cache is warm."""

import importlib
import json
from dataclasses import asdict, replace
from hashlib import sha256
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

from robotactile.model_support.n0_normalization import (
    LEGACY_NORMALIZATION,
    NATIVE_REVISION_ATTRIBUTE,
    UINT8_NORMALIZATION,
    check_native_revision,
    main,
    patch_native_source,
    verify_normalization_source,
)
from robotactile.model_support.n0_server import (
    load_native_server,
    serve,
    server_command,
)
from robotactile.model_support.policies.n0_input_reference import (
    N0TactileProfile,
    N0TactileReference,
)


def profile(mode="current", revision=UINT8_NORMALIZATION):
    return N0TactileProfile(
        image_size=(2, 2),
        slots=("left", "right"),
        sensor_ids=(0, 1),
        reverse_channels=False,
        local_mode=mode,
        global_zero=False,
        dtype="torch.float32",
        use_cfg=False,
        tactile_denoise=False,
        action_cold_clamp=False,
        action_per_frame=12,
        frame_chunk_size=2,
        video_timesteps=(1.0,),
        action_timesteps=(1.0,),
        normalization_revision=revision,
    )


class Recorder:
    def __init__(self):
        self.inputs = []
        self.clears = 0

    def clear_cache(self):
        self.clears += 1

    def encode(self, residual):
        self.inputs.append(residual.copy())
        return residual[:, :, ::4].copy()


def observation(value):
    image = np.full((2, 2, 3), value, dtype=np.uint8)
    sensor = SimpleNamespace(payload_present=True, payload=image)
    return SimpleNamespace(sensor=lambda slot: sensor)


def reference_run(values, mode="current", revision=UINT8_NORMALIZATION):
    pytest.importorskip("cv2")
    global_encoder, local_encoder = Recorder(), Recorder()
    ref = N0TactileReference(profile(mode, revision), global_encoder, local_encoder)
    ref.cold_start(observation(values[0][0]))
    for chunk in values[1:]:
        ref.commit([observation(v) for v in chunk])
    return ref, global_encoder, local_encoder


@pytest.mark.parametrize("mode", ["current", "residual"])
def test_dark_chunks_keep_uint8_domain_across_multiple_cache_commits(mode):
    chunks = [[182], [0] * 4, [1] * 8, [0, 1, 0, 182, 0, 1, 0, 0], [0] * 8]
    ref, global_encoder, local_encoder = reference_run(chunks, mode)
    previous = 182
    for chunk, global_input, local_input in zip(
        chunks, global_encoder.inputs, local_encoder.inputs, strict=True
    ):
        current = np.array(chunk, np.float32)[None, None, :, None, None]
        expected_global = (current - 182) / np.float32(255)
        np.testing.assert_array_equal(
            global_input, np.broadcast_to(expected_global, global_input.shape)
        )
        if mode == "current":
            expected_local = current / np.float32(255) * 2 - 1
        else:
            preceding = np.array([previous] + chunk[:-1], np.float32)[
                None, None, :, None, None
            ]
            expected_local = (current - preceding) / np.float32(255)
        np.testing.assert_array_equal(
            local_input, np.broadcast_to(expected_local, local_input.shape)
        )
        previous = chunk[-1]
    assert global_encoder.clears == local_encoder.clears == 1
    assert ref.commits == 4
    assert asdict(ref.profile)["normalization_revision"] == UINT8_NORMALIZATION


def test_black_cold_seed_and_one_pixels_are_not_unit_float_images():
    _, global_encoder, local_encoder = reference_run([[0], [1] * 4, [0] * 8])
    assert np.all(local_encoder.inputs[0] == -1)
    np.testing.assert_allclose(global_encoder.inputs[1], np.float32(1 / 255))
    np.testing.assert_allclose(local_encoder.inputs[1], np.float32(1 / 255) * 2 - 1)
    assert np.all(global_encoder.inputs[2] == 0)


@pytest.mark.parametrize("mode", ["current", "residual"])
def test_normal_uint8_and_mixed_chunks_are_bitwise_unchanged(mode):
    chunks = [[182], [0, 1, 2, 255], [30, 31, 32, 33, 35, 100, 200, 255]]
    _, new_global, new_local = reference_run(chunks, mode)
    _, old_global, old_local = reference_run(chunks, mode, LEGACY_NORMALIZATION)
    for new, old in ((new_global, old_global), (new_local, old_local)):
        for a, b in zip(new.inputs, old.inputs, strict=True):
            np.testing.assert_array_equal(a, b)


def test_legacy_replay_explicitly_retains_old_black_chunk_error():
    chunks = [[182], [0] * 4]
    _, global_encoder, local_encoder = reference_run(
        chunks, revision=LEGACY_NORMALIZATION
    )
    assert np.all(global_encoder.inputs[1] == -182)
    assert np.all(local_encoder.inputs[1] == -1)
    with pytest.raises(ValueError, match="profile"):
        replace(profile(), normalization_revision="guess")


# The two patch anchors and native global/current formulas are copied from the
# pinned native source (91e1f3ec...), lines 504-519 and 587-603. The fixture omits
# model construction/VAE execution and makes its inputs observable directly.
NATIVE_SOURCE = """import numpy as np
class Native:
    def _preprocess_single_tactile_frame(self, frame):
        frame = np.asarray(frame)
        return frame.astype(np.float32)

    def _encode_tactile_obs(self, tactile_tensor):
        scale = 255.0 if float(tactile_tensor.max()) > 1.5 else 1.0
        first_frames = self.tactile_first_frames
        global_residual = (tactile_tensor - first_frames[:, :, None]) / scale
        local_residual = (tactile_tensor / scale) * 2.0 - 1.0
        return global_residual, local_residual
"""


def test_native_source_patch_changes_real_preprocessor_and_scale_only():
    patched = patch_native_source(
        NATIVE_SOURCE, expected_sha256=sha256(NATIVE_SOURCE.encode()).hexdigest()
    )
    namespace = {}
    exec(compile(patched, "native-test-fixture", "exec"), namespace)
    native = namespace["Native"]()
    native.tactile_first_frames = np.full((2, 3, 2, 2), 182, np.float32)
    for value in (0, 1, 200):
        raw = np.full((2, 3, 8, 2, 2), value, np.uint8)
        tensor = native._preprocess_single_tactile_frame(raw)
        global_input, local_input = native._encode_tactile_obs(tensor)
        np.testing.assert_array_equal(global_input, (tensor - 182) / np.float32(255))
        np.testing.assert_array_equal(local_input, tensor / np.float32(255) * 2 - 1)
    for dtype in (np.float32, np.float64, np.uint16):
        with pytest.raises(ValueError, match="requires uint8"):
            native._preprocess_single_tactile_frame(np.zeros((2, 2, 3), dtype))
    check_native_revision(SimpleNamespace(**namespace), UINT8_NORMALIZATION)


def test_native_source_patch_fails_closed_and_never_overwrites(tmp_path):
    digest = sha256(NATIVE_SOURCE.encode()).hexdigest()
    with pytest.raises(ValueError, match="SHA256"):
        patch_native_source(NATIVE_SOURCE, expected_sha256="0" * 64)
    changed = NATIVE_SOURCE.replace("tactile_tensor.max()", "tactile_tensor.min()")
    with pytest.raises(ValueError, match="unsupported native source"):
        patch_native_source(
            changed, expected_sha256=sha256(changed.encode()).hexdigest()
        )
    patched = patch_native_source(NATIVE_SOURCE, expected_sha256=digest)
    with pytest.raises(ValueError, match="already declares"):
        patch_native_source(
            patched, expected_sha256=sha256(patched.encode()).hexdigest()
        )
    source, output = tmp_path / "original.py", tmp_path / "new.py"
    source.write_text(NATIVE_SOURCE)
    args = ["--source", str(source), "--source-sha256", digest, "--output", str(output)]
    main(args)
    assert output.read_text() == patched
    with pytest.raises(FileExistsError):
        main(args)
    assert source.read_text() == NATIVE_SOURCE


def test_launcher_requires_explicit_agreement_before_starting_native(monkeypatch):
    calls = []
    native = SimpleNamespace(
        TWAM_CONFIGS={"multitask_server": SimpleNamespace(infer_mode="server")},
        run_async_server_mode=lambda *a, **k: None,
        init_logger=lambda: None,
        run=lambda args: calls.append(args),
    )
    for name in ("RANK", "LOCAL_RANK", "WORLD_SIZE"):
        monkeypatch.delenv(name, raising=False)
    with pytest.raises(ValueError, match="revision mismatch"):
        serve(
            native,
            port=1234,
            save_root="unused",
            normalization_revision=UINT8_NORMALIZATION,
        )
    assert calls == []
    setattr(native, NATIVE_REVISION_ATTRIBUTE, UINT8_NORMALIZATION)
    with pytest.raises(ValueError, match="revision mismatch"):
        serve(native, port=1234, save_root="unused")
    serve(
        native,
        port=1234,
        save_root="unused",
        normalization_revision=UINT8_NORMALIZATION,
    )
    assert len(calls) == 1
    command = server_command(
        python=Path("python"),
        port=1234,
        save_root=Path("unused"),
        normalization_revision=UINT8_NORMALIZATION,
    )
    assert command[-2:] == ["--normalization-revision", UINT8_NORMALIZATION]


def source_pair(tmp_path, source=NATIVE_SOURCE):
    checkout = tmp_path / "original"
    package = checkout / "n0_twam"
    package.mkdir(parents=True)
    original = package / "n0_twam_server.py"
    original.write_text(source)
    patched = tmp_path / "independent-server.py"
    base_hash = sha256(source.encode()).hexdigest()
    patched.write_text(patch_native_source(source, expected_sha256=base_hash))
    pin = {
        "path": str(patched),
        "sha256": sha256(patched.read_bytes()).hexdigest(),
        "base_sha256": base_hash,
    }
    return original, patched, pin


def test_readonly_preflight_rejects_pin_drift_and_nonpatch_edits(tmp_path):
    original, patched, pin = source_pair(tmp_path)
    before = (original.read_bytes(), patched.read_bytes())
    assert verify_normalization_source(original, pin) == patched
    main(
        [
            "--source",
            str(original),
            "--source-sha256",
            pin["base_sha256"],
            "--output",
            str(patched),
            "--output-sha256",
            pin["sha256"],
            "--verify-only",
        ]
    )
    assert before == (original.read_bytes(), patched.read_bytes())
    with pytest.raises(ValueError, match="SHA256"):
        verify_normalization_source(original, pin | {"sha256": "0" * 64})
    patched.write_text(patched.read_text() + "EXTRA_CHANGE = True\n")
    with pytest.raises(ValueError, match="exact authorized patch"):
        verify_normalization_source(
            original, pin | {"sha256": sha256(patched.read_bytes()).hexdigest()}
        )
    with pytest.raises(ValueError, match="outside the original checkout"):
        verify_normalization_source(original, pin | {"path": str(original)})


def test_independent_native_load_preserves_package_and_sibling_paths(
    tmp_path, monkeypatch
):
    import sys

    source = (
        NATIVE_SOURCE
        + "\nfrom .dependency import VALUE\nORIGINAL_LOCATION = __file__\n"
    )
    original, _, pin = source_pair(tmp_path, source)
    (original.parent / "__init__.py").write_text("")
    (original.parent / "dependency.py").write_text("VALUE = 42\n")
    monkeypatch.syspath_prepend(str(original.parent.parent))
    for name in ("n0_twam", "n0_twam.n0_twam_server", "n0_twam.dependency"):
        monkeypatch.delitem(sys.modules, name, raising=False)
    importlib.invalidate_caches()
    try:
        native = load_native_server(UINT8_NORMALIZATION, pin)
        assert native.__package__ == "n0_twam"
        assert native.VALUE == 42
        assert str(original) == native.ORIGINAL_LOCATION
        assert native.__spec__.origin == pin["path"]
        check_native_revision(native, UINT8_NORMALIZATION)
        command = server_command(
            python=Path("python"),
            port=1234,
            save_root=tmp_path,
            normalization_revision=UINT8_NORMALIZATION,
            normalization_source=pin,
        )
        assert json.loads(command[-1]) == pin
    finally:
        for name in ("n0_twam", "n0_twam.n0_twam_server", "n0_twam.dependency"):
            sys.modules.pop(name, None)
