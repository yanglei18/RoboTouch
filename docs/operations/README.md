# Run a batch across GPUs

Use this guide when you have a complete execution bundle and need a central
queue and one or more GPU workers. For one policy on a single machine,
[use the local runner](../guides/README.md) instead.

A new batch needs a separate working directory, pinned code, model weights,
task inputs and access to the target GPUs. Leave existing services and
results in place. If a batch is already running, use the
[read-only dashboard](monitoring.md) to check progress and the
[controller guide](controller.md) to understand recovery.

[Deployment commands](commands.md) · [Preparation example](../../examples/deployment/README.md)

## 1. Pin source and environment

Obtain the repository URL and exact commit from the maintainer. Use a new checkout.

```sh
git clone "${SOURCE_URL:?set the source repository URL}" "${SOURCE_DIR:?set a new checkout path}"
git -C "$SOURCE_DIR" checkout --detach "${SOURCE_COMMIT:?set the exact commit SHA}"
cd "$SOURCE_DIR"
git rev-parse HEAD
python3 -m venv "${LOCAL_ENV:?set a new environment path outside the checkout}"
"$LOCAL_ENV/bin/python" -m pip install -e '.[gpu,zmq,preview]'
export PATH="$LOCAL_ENV/bin:$PATH"
```

`pyproject.toml` requires Python >=3.10, NumPy and typing-extensions. Extras
provide NVML bindings (`gpu`), transport (`zmq`) and input previews (`preview`).
The command resolves declared version ranges. Neither the local installation
nor `uv.lock` supplies the native model or Isaac environments on remote nodes.

Record the commit and any local patch, Python and dependency versions, OS,
driver, CUDA, GPU identities, external model and UniVTAC revisions, Isaac and
cuRobo versions, checkpoint and native configuration hashes, task assets,
references and calibration. Obtain missing environment records, weights and
production inputs separately under their licenses. Keep SSH routes, identities
and tokens out of Git.

`manifest.json:source_sha256` identifies the bytes of `source.tar.gz` assembled
from selected files. Retain this hash alongside the Git SHA. Package version
`0.1.0a3` alone cannot identify the executed source.

### Prepare external dependencies

Follow the pinned upstream installation instructions and environment records
from the experiment maintainers.

1. Obtain the frozen request, integration configuration, artifact manifest,
   task registry and source pins. Check out UniVTAC and the selected model
   outside this tree. The UniVTAC factory verifies commit, working tree and task source.
2. Preserve the manifest layout and hashes for weights, native configuration,
   normalizer, prompt and serving metadata. A checkpoint alone is insufficient.
   `model_support/assets/` and `n0_assets.py` consume distinct model contracts.
3. Install robot and scene assets and external configuration. Preserve task,
   action, reset, success and frequency constraints. Obtain recorded inputs,
   rest references and calibration for the same task separately from the registry.
4. Prepare pinned Isaac/IsaacLab, cuRobo, drivers and dependencies on Linux.
   UniVTAC must locate `isaaclab.app`. Check task assets and GPU access separately.
   Use the model service's own Python environment for N0 and other policies.
5. Record actual paths in runtime, request and integration files. Ensure each
   process can import the package or declared source. Local editable installation
   does not install remote dependencies. `deploy` transfers only declared files.

Explicitly record these choices for reproducibility, including fields with defaults.
Use the full versioned configuration for each model.

| Configuration | Required details |
|---|---|
| Node `runtime.json` | `PythonRuntime` accepts only `python` (absolute interpreter path), `pythonpath`, `environment` and `working_directory`. Keep model settings separate. |
| Frozen UniVTAC request | Preserve `upstream_root`, `runtime_dir`, `simulator_device`, `launcher_args`, task, policy, seed, action and episode limits, and reference paths in the complete matching request. |
| Deployment component options | Preserve the factory and `action_execution_contract`. Bind `request` and `request_sha256` to the actual file. Follow the factory for other fields. |
| N0-TWAM component options | Set `source_root`, `integration_config`, `model_root`, `n0_python` and `server_startup_s`. Match `model_root` to manifest `bundle_root`. See normalization pins below. |
| N0-TWAM integration | Set `schema_version=robotactile-model-integration-config-v1`, `integration_id=n0_twam`, `artifact_manifest`, `device` and `transport=official_websocket`. Match manifest revision, paths and hashes to serving files. |
| ACT / UniVTAC | Use per-task and per-profile checkpoints, dataset statistics, integration configs and manifests with a shared encoder. Pin `policy_kind=act`, device, action contract and episode limits. |
| Other models | Follow each factory and `model_support/assets/`. Use `native_config_schema(name)` for native policy fields. |
| Node `environment.json` and fleet | Follow the matching template for paths, devices, routes and environment values. Keep credentials in private external files. |

Report missing revisions, bundles, assets or environment records. The preparer
cannot infer them. Preserve the original model, task and contract.

## 2. Prepare a frozen batch

Supply a complete protocol-matched template with `queue.json`, matching fleet,
per-node `runtime.json` and `environment.json`, and exactly one unique task per
context. The input directory must contain both files below.

- `tasks/<task>/control/seed-<template-seed>/request.json`
- `tasks/<task>/control/rest-reference.json`

Index model identity JSON by task. Match `task_id`, `checkpoint_sha256` and
`config_sha256` to the template request. Preserve the F1/F3/F6 manifests and
other required template fields and semantics.

Set all variables and run the [preparation command](../../examples/deployment/README.md#portable-batch-preparation).
The parent directory of `NEW_BATCH` must exist and `NEW_BATCH` must be new.
Use absolute POSIX paths for all three remote roots. Derive `SEED_START`,
`TEST_ROLLOUTS` and normalization from the task protocol. The N0 preparer
selects the default fault definitions automatically.
Report unsupported configurations without changing onset, dose, template,
condition or cohort.

### ACT sampling frequency and episode limits

Use the explicit version marker in the [development guide](../extend/engine.md)
to convert frozen 60 Hz parameters to 120 Hz while preserving physical durations.
The kernel conversion leaves model selection, identities and requests to the
batch preparer. Supply matching templates and external assets. Private ACT
launch scripts and task-bound inputs are excluded from this source distribution.

Before freezing the protocol, match the request to `EpisodeLimits`.
Set `max_queries = max_observation_steps - 1` and `max_actions = max_control_cycles`.
Match invalid-action and action-rejection policies. ACT treats request
`wall_timeout_s` as a scoring boundary, so set `scoring_wall_timeout_s` to the
same value. The 7200-second choice belongs to one authorized batch. Preserve
runner checks and keep the N0 infrastructure-only timeout contract separate.

Freeze sampling conversion and task budgets independently. Early termination
consumes a prefix of the noise plan. Do not extend the action budget to cover
the entire window. Corrections after manifest or queue freeze require an
authorized separate lineage with original artifacts retained.

For N0, pass `--normalization-revision uint8_fixed_255_v1` and
`--normalization-source` pointing to a JSON pin with `path`, `sha256` and
`base_sha256`. Historical runs retain their frozen revision. Prepare the native
file separately. The preparer records
its identity without installing or modifying it.

Use `--template-fleet` for the matching fleet, `--proxy-jump` for routing and
repeatable `--proxy-jump-exclude-node` for exceptions. Check inherited interpreter,
model paths and hardware against the target environment.

Outputs include `manifest.json`, `queue.json`, `fleet.json`, `noise-contract.json`,
`deployment.json`, `source.tar.gz`, `tasks/`, `nodes/`, `transfer/` and
`control/node-tokens.json`. Preparation opens no SSH connections, starts no
experiments and imports no historical acceptances. Keep the batch private.
Share only a separate handoff stripped of credentials.

## 3. Check locally, transfer and launch

`deploy` has no `--check-only` flag. This Python API parses the declaration
and checks local file pins and target structure without SSH or printing tokens.
The preparer already performs this check. Repeat only if inputs changed.

```sh
python - "$NEW_BATCH/deployment.json" <<'PY'
import sys
from pathlib import Path
from robotouch.deployment import prepare_deployment

_, prepared = prepare_deployment(Path(sys.argv[1]))
print({"local_deployment_declaration": "valid", "nodes": len(prepared), "launches": 0})
PY
```

Check SSH, remote files, GPUs, weights and model compatibility separately.
Once authorized, transfer the declared files.

```sh
python -m robotouch.cli deploy \
  --config "$NEW_BATCH/deployment.json" \
  --output "$NEW_BATCH/deployment-receipt.json"
```

`deploy` writes remote files without installing external environments or
starting workers. Use a new receipt path. Launch with the same batch and
the frozen coordinator port.

```sh
python -m robotouch.cli batch-serve \
  --plan "$NEW_BATCH/queue.json" \
  --fleet "$NEW_BATCH/fleet.json" \
  --state "$NEW_BATCH/control/batch-state" \
  --tokens "$NEW_BATCH/control/node-tokens.json" \
  --port "${BATCH_PORT:?use the frozen coordinator port}" \
  --fleet-status "$NEW_BATCH/control/batch-state/fleet-status.json" \
  --max-restarts "${CONTROL_RESTART_LIMIT:?set the approved control restart limit}"
```

**Invoking `batch-serve` starts the coordinator and fleet and may start GPU workers.**
There is no separate `--launch` flag. Run a single authorized instance.
Control restart limits are independent of experiment attempt limits. This
example assumes a new batch without recovery configuration. Preserve any
approved `--recovery-config` or `--historical-source` arguments exactly.
Leave existing executions on their pinned versions and preserve retry grants.

## 4. Read-only monitoring and result reproduction

`batch-serve` writes the fleet path and fleet/queue content hashes to
`control/batch-state/batch-service-status.json`. After it appears, run the
collector in a separate terminal if no collector already owns this batch.

```sh
python -m robotouch.cli gpu-collect --batch "$NEW_BATCH" --interval 30
```

`active_fleet()` reads `fleet_path` from service status and checks the schema,
fleet/queue hashes, absolute non-symlink path inside the batch and node identity.
Only legacy status lacking that field falls back to `command` and `fleet_sha256`
in `control/launch-receipt.json`. Never fabricate receipts for monitoring.

The collector uses the latest declared fleet even when service status is stale
or the service has stopped. Fresh GPU telemetry cannot establish control health.
The separate `ExistingFleetChannels` maintenance API still requires the actual
PID and full command from the legacy launch receipt to verify process ownership.

The collector reads remote NVML via separate SSH connections and writes local
telemetry and a singleton lock. Configure the dashboard bridge and service
separately using actual coordinator paths and [monitoring instructions](monitoring.md).
Monitoring preserves acceptance and retry state. GPU occupancy, API responses
and live processes cannot prove rollout completion. Keep stale or missing
samples marked stale or unknown.

For a remote coordinator, keep the server ledger as sole writer. Use
`remote_snapshot_command` for read-only summaries. The collector accepts
`--fleet` for a read-only mirror inside the batch with a nonempty subset of queue
nodes. Allow for transfer time in polling intervals and staleness thresholds.
See [remote mirror settings](monitoring.md#remote-central-coordinator-json-only-local-mirror).

With the original node plan and matching ledger, extract and summarize accepted records offline.

```sh
python -m robotouch.cli batch-snapshot \
  --plan "${NODE_PLAN:?set the original supported batch plan}" \
  --ledger "${LEDGER_PATH:?set its matching ledger}" \
  --output "${SNAPSHOT_OUT:?set a new external snapshot file}"
python -m robotouch.cli batch-summary --source "$SNAPSHOT_OUT"
```

Use a supported original batch plan for `batch-snapshot`. A queue-node control
envelope is incompatible. Repeat `--source` across nodes. The summary reports
recorded accepted metrics only. For scientific revalidation, supply the original
frozen protocol, explicitly selected complete publications and a trusted validator.

```sh
python -m robotouch.cli score \
  --protocol "${PROTOCOL_PATH:?set the original frozen protocol}" \
  --publication "${PUBLICATION_PATH:?set the original publication}" \
  --validator "${VALIDATOR_SPEC:?set the trusted module:callable}" \
  --validator-sha256 "${VALIDATOR_SHA256:?set the frozen validator pin}"
```

Repeat `--publication` for each group under the original selection rule.
Never cherry-pick attempts or splice conditions. Use trusted source and the
original validator pin. Reject arbitrary executable entry points supplied by
result bundles. Report coverage, missing and ineligible groups, paired denominators
and the original cohort. `score` rejects engineering smoke runs.

`replay-outcome` supports only offline replay of the specified lift-bottle rule.
A closed-loop rerun requires frozen assets, the external environment and a new
authorized execution that preserves historical results.

## Scope

RoboTouch exposes preparation, transfer, control and artifact readers. Obtain
versioned production environments, full templates, input evidence and missing
checkpoints from the experiment maintainers. This handoff includes no universal
installer or runtime acceptance record. The service-status-to-collector path
has no execution verification in this handoff. See [development](../extend/engine.md)
and [control lifecycle](controller.md).
