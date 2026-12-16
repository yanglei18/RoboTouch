# RoboTouch external assets

For a first GPU run, follow the [Insert Hole walkthrough](../../examples/real_task/README.md#prepare-the-inputs).
The [CPU example](../../README.md#quick-start) needs no external files.

## Task files for local evaluation

| What you need | How to get it |
|---|---|
| Simulator and scene | Prepare [UniVTAC at the pinned revision](https://github.com/univtac/UniVTAC/tree/05bcd3edb92237107efa40105292a24f1a9fd761), Isaac Sim, Isaac Lab, cuRobo and TacEx. See [standalone setup](../../examples/real_task/README.md#1-set-up-the-simulator-environment). |
| Task protocol and tactile reference | The [120 Hz task bundle](../../resources/RoboTouch-120Hz-tasks.zip) comes with the Git checkout. |
| ACT weights | [Run ACT](../../examples/real_task/README.md#check-one-seed-with-the-released-act-model) or provide your own [model file](../../examples/real_task/README.md#write-your-entry-point). |

To prepare every task without a simulator, run this in your installed checkout.

```bash
python scripts/prepare_assets.py --all
```

For just one task, replace `--all` with `--task insert_hole`.
The [installer](../../scripts/prepare_assets.py) checks the bundled ZIP against
[its hash](../../examples/real_task/task-inputs.json) and falls back to the
pinned release on GitHub if the ZIP is absent. It reads only
`<task>/protocol.json` and `<task>/rest-reference.json`. It checks the
protocol, task, seeds, condition order, manifests and rest reference
before installing any task. Existing matching task folders stay in place.

**Using an original archive?** Pass `--source /path/to/tasks`, the path to
a ZIP or an HTTPS ZIP URL. The ZIP must contain the task folders at its
root. Local directories can also use `<task>/control/rest-reference.json`.
Choose a separate `--output /path/to/assets` to keep multiple copies.
Pass `--assets /path/to/assets/insert_hole` to `robotouch evaluate` to
select a specific copy.

### What the task files contain

The portable bundle provides eight task protocols and paired, no-contact
tactile references for local simulation. In the portable copy, the three
machine-specific paths in each archived component case refer to relative
names for the model config, per-seed request and rest reference. The local
SDK binds its model and environment directly. It never launches a historical
worker from those paths. No worker requests or server credentials are included.

This changes the file and protocol hashes. The installer recognizes both
[portable file hashes](../../examples/real_task/task-inputs.json) and
[original file hashes](../../examples/reproduction/model-lineage.json).
Both copies use the same manifests, seeds, order, limits, acceptance rules
and rest bytes. Use the same copy throughout a resumable run. Formal
campaigns retain their original protocol identities and deployment inputs.

## ACT downloads

[UniVTAC on Hugging Face](https://huggingface.co/datasets/byml/UniVTAC/tree/e1aee7b0c95543b535e0146b2de3ee1bc6ddaabd/checkpoints)
provides all eight task-specific checkpoint and statistics pairs plus
a shared encoder. The [ACT helper](../../scripts/prepare_act.py) downloads
only `<task>/univtac/policy_last.ckpt`, `<task>/univtac/dataset_stats.pkl`
and `encoder.pth` for the selected task. The first download is about 548 MB.
Subsequent tasks reuse the encoder. The published SHA-256 values match the
recorded weights. The original experiment did not record its download
location.

```bash
python scripts/prepare_act.py --task lift_can --download
```

The helper checks file contents before writing a manifest. It leaves
existing weights untouched. For a machine without internet access,
[prepare ACT from local files](../../examples/real_task/README.md#check-one-seed-with-the-released-act-model).
Use trusted model files. Inference loads serialized weights and statistics.
Check the [upstream terms](../../THIRD_PARTY_NOTICES.md) before redistributing
external assets. The [historical inventory](../../examples/reproduction/missing-materials.json)
describes what was available when the reference data was assembled.

## Match the archived experiment variant

Find the full commit and hashes under `models.<key>.tasks.<task>.checkpoint`
in [model-lineage.json](../../examples/reproduction/model-lineage.json).
[SOURCE_PINS](../../src/robotouch/model_support/assets/io.py) lists the source
revisions for ACT, FTP-1, N0-VTLA and optional Dream-Tac. Compare
`model_code_commit`, the SHA-256 of the weight file (`checkpoint_sha256`)
and the recorded companion file hashes. A missing or mismatched file leaves
that task unreproduced. Keep alternative checkpoints in a separate run.

| Model key and source commit | Required assets | Weight source recorded for the snapshot |
|---|---|---|
| N0-TWAM · `n0_twam` · `c43a2160` | Shared eight-task checkpoint, serving bundle, config, normalizer and prompt manifest | SHA-256 recorded. Filename, public repository and revision unknown. |
| UniVTAC ACT · `act` · `05bcd3ed` | Eight task-specific `policy_last.ckpt` files, configs, stats and shared encoder. Keep StrictACT `policy_best` separate. | Original source unrecorded. [Matching public files for all eight tasks](#act-downloads). |
| FTP-1 · `ftp1` · `89fa681d` | Six task-specific step 19999 checkpoints, HPT assets, configs and normalization files. Use runtime ID `ftp1_policy`. Excludes `grasp_classify` and `insert_HDMI`. | `MJJJJ1064/ftp1_univtac_finetune` at `620ac69b4fffd2341300cfef1b1d224d56710ed3`. Weight terms unspecified in the record. |
| N0-VTLA mixed8 · `n0_vtla` · `03a0ce4d` | Locally trained `train759` step 160000 `model.safetensors`, normalizer, training config and serving bundle | Public training location and weight revision unknown. Official and initialization weights are different models. |

Dream-Tac (`dream_tac`, `14bab51d`) is an optional adapter outside the four
paper models. Its checkpoint tree, stats and experiment config are user
supplied and unverified. See the [file-level notice](../../THIRD_PARTY_NOTICES.md).

## Prepare the execution environment

1. Supply the pinned UniVTAC tasks, robot and scene assets. Record Linux,
   GPU, driver, CUDA, Isaac Sim, Isaac Lab, cuRobo and model environment
   versions separately. The repository lockfile covers only part of this stack.
2. Configure local paths in each model manifest and integration config.
   Keep credentials outside the checkout. Node `runtime.json` accepts only
   `python`, `pythonpath`, `environment` and `working_directory`.
3. Supply trusted task requests, Clean rest references, spatial calibration,
   normalization pins and the frozen cohort. Follow the
   [deployment example](../../examples/deployment/README.md) for queue and fleet
   inputs. The public records lack a complete execution bundle and a mapping
   from every accepted group to its worker archive. Record Git commits and
   source archive digests separately.

## Required inputs and paths

Prepare each item against its frozen contract. The source package has no
universal Isaac or model installer. This inventory records interface requirements.
It provides no download checks, model load results or runtime acceptance evidence.

| Asset | Handoff | Configuration |
|---|---|---|
| RoboTouch | Git SHA, local patches if any, and actual archive digest | Batch `manifest.json:source_sha256` identifies the source archive. Record the Git SHA separately. |
| UniVTAC and tasks | Pinned upstream revision, task source, robot and scene assets | Request `upstream_root` and `runtime_dir`, frozen task registry and request |
| Simulator | Linux, Isaac/IsaacLab, cuRobo, driver, CUDA, GPU and Python versions | Node `runtime.json` fields `python`, `pythonpath`, `environment` and `working_directory` |
| Model environment | Checkout, revision, dedicated interpreter and dependencies | Component options, integration config and artifact manifest |
| Checkpoint bundle | Weights, native config, normalizer or dataset stats, encoder, prompt, serving metadata and hashes | Absolute paths and digests in each model manifest |
| Tactile evidence | Recordings for the same task, Clean rest reference, spatial calibration and normalization pin | `tasks/<task>/control/seed-<template-seed>/request.json`, `tasks/<task>/control/rest-reference.json` and frozen contract |
| Batch and nodes | Complete queue and fleet templates, per-node runtime and environment, model identity, cohort and seeds | Explicit [batch preparation arguments](../../examples/deployment/README.md) |

Keep model configuration outside `PythonRuntime`. Install dependencies separately
on remote hosts and in model service environments. `deploy` transfers only
declared files. Exclude private SSH routes and tokens from shared materials.

## Model runtime requirements

Use the revisions in [assets/io.py](../../src/robotouch/model_support/assets/io.py)
and each model manifest. Keep the pinned revisions even when newer releases exist.

| Model | Runtime and configuration |
|---|---|
| N0-TWAM `n0_twam` | Supply the external checkout and serving bundle. Set `source_root`, `integration_config`, `model_root` and `n0_python` in component options. Match `model_root` to manifest `bundle_root`. |
| ACT `act` | Supply UniVTAC, a shared encoder and separate checkpoint, stats, integration config and manifest per task and profile. Keep official `policy_last.ckpt` and historical StrictACT `policy_best` identities distinct. |
| FTP-1 `ftp1` | Supply the `ftp1-policy` checkout, per-task checkpoints, complete serving resources, input and action settings. Check weight and dependency terms in the notices and upstream records. |
| N0-VTLA `n0_vtla` | Supply the N0-VTLA checkout, task-specific serving bundle, official ZMQ interface and manifest. Follow the official adapter contract for task coverage. |
| Optional Dream-Tac `dream_tac` | Supply the checkout, checkpoint tree, stats, experiment config and serving environment. The contract records `user_supplied_unverified`. |

**N0-VTLA mixed8** shares registry key `n0_vtla` with the official adapter but
has a distinct experiment identity and eight-task authorization. Supply its
actual training config, final checkpoint, execution source and manifest.
Attribute these locally trained weights and results separately from official
models. The source distribution excludes mixed8 weights and private batches.

For N0-TWAM set `integration_id=n0_twam` and `transport=official_websocket`.
Follow each other model's own schema. Inspect parameters with
`native_config_schema(name)` and inject resources via `native_registry(resources, ...)`.

## Batch paths and missing inputs

Supply `--remote-outputs`, `--remote-source-root` and `--remote-state-root` as
canonical absolute POSIX paths. The [N0 preparation command](../../examples/deployment/README.md#portable-batch-preparation)
loads the default fault definitions automatically. Specify the template,
input evidence, model identities, `--normalization-revision uint8_fixed_255_v1`
and a matching `--normalization-source`. See [normalization](../archive/n0-inputs.md).

New formal runs use the [default RoboTouch protocol](../noise-baseline.md).
Record gaps in model support, task-specific references, approved sampling
conversions and original settings. Preserve tasks, dose, seeds and evidence
requirements. Historical workers and results retain their frozen identities.

Complete external reproduction still requires shareable environment records,
weights and input bundles. See [reproducible deployment](../operations/README.md),
[provenance](../provenance/README.md) and [third-party notices](../../THIRD_PARTY_NOTICES.md)
for setup, attribution and distribution limits.
