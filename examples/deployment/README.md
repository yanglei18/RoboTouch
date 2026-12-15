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
| `prepare_noise_batch.py` | Freeze a separate batch with the default protocol, input evidence and model identities. |
| `n0_input_server.py`, `validate_n0_inputs.py` | Serve N0 inputs and validate evidence at the input boundary. |
| `export_input_previews.py`, `univtac_task_capture.py` | Export or capture inputs. Previews alone cannot verify encoder inputs or task success rates. |
| `legacy_n0.py`, `legacy_models.py`, `legacy_retrained.py`, `legacy_univtac.py` | Adapt external runtimes. Keep these names because frozen factory paths may reference them. |
| `historical_pending.py` | Read historical data without granting acceptance or retries. |
| `robotactile-supervisor@.service` | Service template requiring approved local paths. |

Install external model code, weights, Isaac and dependencies separately. Supply
your own SSH credentials, server addresses, checkpoints and queue/fleet configuration.

## Portable batch preparation

The N0 60 Hz preparer loads the [default RoboTouch protocol](../../docs/noise-baseline.md)
automatically. Supply the frozen task templates. If you pass `--contract`
explicitly, its content must match the default. The preparer rejects changes
to the cohort or noise parameters. Other model preparers must call
`require_baseline_protocol()` before writing queues or deploying. Use the approved
ACT derivation for 120 Hz to preserve physical timing.

Set the remaining variables to the inputs for your batch. Keep the
[N0 normalization](../../docs/n0-input-normalization.md) source pinned separately.

```sh
python examples/deployment/prepare_noise_batch.py \
  --template "${TEMPLATE_BATCH:?set the template batch directory}" \
  --inputs "${INPUT_EVIDENCE:?set the recorded input evidence directory}" \
  --model-identities "${MODEL_IDENTITIES:?set the model identity file}" \
  --normalization-revision uint8_fixed_255_v1 \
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

Point `NORMALIZATION_SOURCE` to a JSON file containing `path`, `sha256` and
`base_sha256`. Preparation records the pin without installing or rewriting the
native file. Specify routing with
`--template-fleet`, `--proxy-jump` and repeatable `--proxy-jump-exclude-node`.

Keep batch directories, host details, tokens, identities and receipts outside the
source tree and source packages. Preparation grants no permission to deploy,
retry or stop jobs. It creates neither the dashboard configuration nor the
external runtime or weights.

Use `prepare_deployment()` for local checks. There is no `deploy --check-only`.
Launch only one authorized `batch-serve` instance with the frozen files and
`NEW_BATCH/control/node-tokens.json`. The command starts execution directly
without a `--launch` flag.
