# Deployment examples

Use [deploy, batch-serve, dashboard and gpu-collect](../../docs/deployment-entrypoints.md)
for routine operations. These scripts prepare protocols and connect external models.
Running `--help` only displays arguments.

Follow [Reproducible deployment](../../docs/reproducible-deployment.md) to pin source
and dependencies, prepare a batch, check local files, transfer, launch and read results.
See [Development](../../docs/development.md) for extension interfaces. Use a separate
output directory for each new operation and leave existing batches in place.

## Files

| File | Purpose |
|---|---|
| `prepare_noise_batch.py` | Freeze a separate batch with an explicit contract, input evidence and model identities. |
| `n0_input_server.py`, `validate_n0_inputs.py` | Serve N0 inputs and validate evidence at the input boundary. |
| `export_input_previews.py`, `univtac_task_capture.py` | Export or capture inputs. Previews alone cannot verify encoder inputs or task success rates. |
| `legacy_n0.py`, `legacy_models.py`, `legacy_retrained.py`, `legacy_univtac.py` | Adapt external runtimes. Keep these names because frozen factory paths may reference them. |
| `historical_pending.py` | Read historical data without granting acceptance or retries. |
| `robotactile-supervisor@.service` | Service template requiring approved local paths. |

Install external model code, weights, Isaac and dependencies separately. Supply
your own SSH credentials, server addresses, checkpoints and queue/fleet configuration.

## Portable batch preparation

Follow the [noise baseline](../../docs/noise-baseline.md). This N0 60 Hz entry point
requires the approved response-v2 contract and frozen task templates. It rejects
changes to the cohort or noise parameters. Other model preparers must call
`require_baseline_protocol()` before writing queues or deploying. Use the approved
ACT derivation for 120 Hz to preserve physical timing.

Review the contract and [normalization versions](../../docs/n0-input-normalization.md).
Set each variable to an authorized input before running the template.

```sh
python examples/deployment/prepare_noise_batch.py \
  --template "${TEMPLATE_BATCH:?set the template batch directory}" \
  --inputs "${INPUT_EVIDENCE:?set the recorded input evidence directory}" \
  --contract "${NOISE_CONTRACT:?set the explicit versioned contract file}" \
  --model-identities "${MODEL_IDENTITIES:?set the model identity file}" \
  --normalization-revision "${NORMALIZATION_REVISION:?set the approved normalization revision}" \
  --normalization-source "${NORMALIZATION_SOURCE:?set the approved native-source JSON pin}" \
  --output "${NEW_BATCH:?set a new external output directory}" \
  --seed-start "${SEED_START:?set the approved seed start}" \
  --test-rollouts "${TEST_ROLLOUTS:?set the approved cohort size}" \
  --port "${BATCH_PORT:?set the approved control port}" \
  --remote-outputs "${REMOTE_OUTPUTS:?set an absolute POSIX directory}" \
  --remote-source-root "${REMOTE_SOURCE_ROOT:?set an absolute POSIX directory}" \
  --remote-state-root "${REMOTE_STATE_ROOT:?set an absolute POSIX directory}"
```

Supply a matching template queue and fleet, task-specific tactile references and
calibration, model and checkpoint identities, and the corresponding native runtime.
Check inherited settings against the target environment. Keep frozen templates intact.

For response-v2 (`optical_raw_response_v2`), set `NORMALIZATION_REVISION=uint8_fixed_255_v1`
and point `NORMALIZATION_SOURCE` to a JSON file containing `path`, `sha256` and
`base_sha256`. Preparation records the pin without installing or rewriting the
native file. For other contracts use their frozen revision. Specify routing with
`--template-fleet`, `--proxy-jump` and repeatable `--proxy-jump-exclude-node`.

Keep batch directories, host details, tokens, identities and receipts outside the
source tree and source packages. Preparation grants no permission to deploy,
retry or stop jobs. It creates neither the dashboard configuration nor the
external runtime or weights.

Use `prepare_deployment()` for local checks. There is no `deploy --check-only`.
Launch only one authorized `batch-serve` instance with the frozen files and
`NEW_BATCH/control/node-tokens.json`. The command starts execution directly
without a `--launch` flag.
