# N0 tactile uint8 normalization

`uint8_fixed_255_v1` uses the declared uint8 input domain for every cold seed and
grounding chunk. Global input is `(current - first) / 255`; local `current` input
is `2 * current / 255 - 1`. Local `residual` uses the same fixed denominator and
the preceding frame, including across commits. Resizing, channel order, BF16
conversion, VAE weights, cache lifetime, temporal sampling and diffusion stay
unchanged. A black chunk after a first-frame value of 182 therefore has global
input `-182/255`, not `-182`. Black local-current input remains `-1`.

The previous content-dependent denominator is named `legacy_chunk_max_v0`.
It is retained explicitly for historical reconstruction. Chunks with maximum
greater than 1.5 are bitwise unchanged by the fix; all-black and 0/1 uint8
chunks no longer become a different numerical domain.

## Offline reference

`N0TactileProfile.normalization_revision` defaults to `uint8_fixed_255_v1` and is
included in the serialized profile/hash. For old captures construct the profile
with `normalization_revision="legacy_chunk_max_v0"`. The validation CLI
`examples/deployment/validate_n0_inputs.py` requires `--normalization-revision`
explicitly. A corrected-reference comparison against old native captures may
properly report mismatches; it is not a validation of corrected native serving.

To collect pre-VAE inputs, supply independent recorder encoders implementing
`clear_cache()` and `encode(residual)` to `N0TactileReference`, then replay the
cold seed and original complete commits. An encoder must return the expected
one-frame cold/first-commit and two-frame subsequent latent geometry. Keep
separate histories per condition and per global/local stream. Existing offline
`collect_inputs` helpers use this interface unchanged.

## Native source and launch

The native N0 package is an external asset, not vendored here. The packaged
source preparation entry below creates a distinct corrected file, validates the
caller-pinned original SHA256 and exact method anchors, and prints both hashes.
It rejects existing output files, already patched sources and unknown layouts.
No installed source, frozen pack or running process is modified automatically.

```sh
python -m robotactile.model_support.n0_normalization \
  --source /original/N0-TWAM/n0_twam/n0_twam_server.py \
  --source-sha256 ORIGINAL_SHA256 \
  --output /new-pack/N0-TWAM/n0_twam/n0_twam_server.py
```

Prepare a separately authorized source pack around that file and record its
new source hash; a frozen protocol's source pins cannot silently be reused.
The patch checks `np.uint8` at `_preprocess_single_tactile_frame`, before the
native float conversion, and replaces only `_encode_tactile_obs`'s scale with
255. Input floats, including float [0,1], fail closed for this revision. Retain
their legacy source when reproducing the old float-compatible path. Synthetic
black tactile is still zero in the explicit uint8 numerical domain.

The actual local launcher (also used by `examples/deployment/n0_input_server.py`)
requires agreement between the source's revision marker and the requested flag:

```sh
python -m torch.distributed.run --standalone --nproc-per-node=1 \
  --module robotactile.model_support.n0_server \
  --port 12345 --save-root /new-output \
  --normalization-revision uint8_fixed_255_v1
```

`server_command(..., normalization_revision="uint8_fixed_255_v1")` emits that
flag. Omitting it preserves the legacy launcher contract and rejects corrected
source, while selecting the new flag rejects unpatched source. This is local
source preparation and a checked launch path, **not a deployed correction**.

## Existing batch preparation and bridge

`load_n0_assets` still verifies the original released checkout's commit, origin
and clean state, plus all original model/manifest hashes. Do not patch that
checkout or relabel its hashes. The batch path selects a separate server file
outside the original checkout, while all other imports/assets remain bound to
the verified original package. Loading preserves `__package__` for relative
imports and the original `__file__` for native sibling-path resolution;
`__spec__.origin` identifies the independent patched file.

Create a local JSON pin selecting the explicitly prepared file on each target:

```json
{
  "path": "/new-independent-source/n0_twam_server.py",
  "sha256": "SHA256_OF_PATCHED_FILE",
  "base_sha256": "SHA256_OF_ORIGINAL_SERVER"
}
```

The existing `prepare_noise_batch.py` accepts
`--normalization-revision uint8_fixed_255_v1 --normalization-source /local/pin.json`.
Contracts containing the `optical_raw_response_v2` registry fail preparation if
fixed255 is not explicitly selected. The fixed revision also requires a complete
pin. The descriptor is frozen in each component's existing options and the new
batch manifest; the bridge records it with the revision in `identity.json` and
forwards it through `server_command`. Older contracts without these options
retain `legacy_chunk_max_v0`. No new scheduler or service loop is introduced.

Preparation validates descriptor syntax only; it does not connect to targets,
upload the independent file, rewrite model asset manifests or validate remote
bytes. Before a future authorized execution, run this read-only preflight in the
target's existing source environment (paths and hashes must match the descriptor):

```sh
python -m robotactile.model_support.n0_normalization \
  --source /original/N0-TWAM/n0_twam/n0_twam_server.py \
  --source-sha256 ORIGINAL_SHA256 \
  --output /new-independent-source/n0_twam_server.py \
  --output-sha256 PATCHED_SHA256 --verify-only
```

Preflight does not import native code or create files. It checks both hashes and
requires the selected bytes to equal the exact deterministic patch of the
original server; arbitrary additional changes are rejected. The bridge repeats
this before service creation, and the launcher verifies again before executing
the selected module. Full startup, GPU/model initialization and rollout were not
executed during this local implementation. Complete native server source was
not locally available; full-source deployment verification remains a prerequisite.

## Evidence boundary

New sampled NPZ exports declare `sampled_schema=robotactile.sampled-tactile.v2`.
`source_time_s` and `delivery_time_s` have shape `[sample, slot]`, ordered by
`slot_ids`; delayed or skewed sources use their actual per-slot provenance.
Erased sources use index `-1` and time `NaN`, not time zero. Historical exports
are not rewritten: their one-dimensional `source_time_s` stored the Clean
delivery clock, so it must not be interpreted as a delayed source timestamp.
This metadata correction does not change delivered RGB, sampling or VAE inputs.

Tests cover black and 0/1 chunks, mixed/normal uint8, repeated cache commits,
legacy replay, patched native arithmetic, ingress rejection and launcher guards.
The independent native fixture exercises preprocessing without a real model.
Offline VAE outputs are a separate check, not closed-loop task success. Observed
global tactile input is covered; action-stage generated global latents are not
observations and are not claimed to match or be repaired by this change.
