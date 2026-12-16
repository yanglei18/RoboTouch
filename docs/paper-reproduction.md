# Reproducing an archived evaluation

Choose the path that matches the evidence you have.

| Goal | Start here |
|---|---|
| Recompute the archived rates on CPU | [Export the tables](../examples/reproduction/README.md) from the included success counts. |
| Understand which runs the numbers represent | Check the [four snapshots and denominators](snapshot-metrics.md#snapshot-coverage), [model versions](paper-model-versions.md) and [known gaps](../examples/reproduction/missing-materials.json). |
| Run a new policy locally | Follow the [one-file model guide](../README.md#evaluate-your-model). |
| Run an independent batch with your own execution bundle | Use the [GPU instructions below](#gpu-evaluation-with-an-independent-execution-bundle). |

The archive covers 30 model–task pairs and 450 condition rows. Its counts
cannot reconstruct the report's separate source matrix. See
[report and archive](benchmark.md#report-and-archive) before comparing scores.

## Identify the inputs

From the repository root, inspect a model's weights, configuration,
source pins and missing materials. The selectors are `n0_twam`, `act`,
`ftp1` and `n0_vtla`.

```sh
python3 -B scripts/paper_reproduce.py describe --model n0_vtla
```

The [frozen excerpts](../examples/reproduction/frozen/) retain scientific
settings and protocol hashes. They omit machine-specific `component_cases`.
A runnable bundle needs full protocols, requests and factory pins.

| Policy | Frozen tactile sampling |
|---|---|
| N0-TWAM | 60 Hz |
| ACT | 120 Hz, converted once from 60 Hz to preserve physical durations |
| FTP-1 | ACT's 120 Hz manifests, with no further conversion |
| N0-VTLA mixed8 | 60 Hz touch, 10 Hz actions and 120 Hz simulation, first 20 seeds |

Keep the [default protocol](noise-baseline.md), task-specific rest images,
calibration, operator seeds, windows, condition order and acceptance rules
fixed. Contact trajectories and exposure can still differ. All 30 archived
protocols use the `engineering` evidence tier.

## GPU evaluation with an independent execution bundle

The repository does not provide a complete public production bundle. Follow the [external asset guide](external-assets.md) and [deployment instructions](reproducible-deployment.md) to supply weights, normalizers, encoders, task assets, rest references, calibration and native environments. Match each weight file to the recorded task hash. Leave unconfirmed downloads unresolved instead of substituting a newer checkpoint. Pin code and environment separately. Running the current source constitutes a new execution.

A trusted preparation process must provide matching `queue.json`, `fleet.json`, full per-task protocols and requests, model integration settings, runtime, pinned source, factory and validator, retry policy and an external node-token file. Prepare a fresh complete cohort. The FTP continuation queue contains only 547 pending groups and cannot stand in for 600. Machine-specific production paths require explicit preparation. Production credentials, SSH routes and node tokens remain external.

The wrapper does not generate protocols, rewrite paths, authorize retries or transfer files. Use it only after deploying the environment and declarations. Obtain values from the independent bundle. The example paths below are local placeholders outside the authors’ production directories.

```sh
export MODEL=n0_vtla
export BATCH=/data/reproduction/n0-vtla-mixed8
export TOKENS=/data/reproduction/private/node-tokens.json
export STATE=/data/reproduction/n0-vtla-mixed8/control/batch-state
export PORT=8780
export CONTROL_RESTART_LIMIT=8

python3 -B scripts/paper_reproduce.py launch \
  --model "$MODEL" --batch "$BATCH" --tokens "$TOKENS" \
  --state "$STATE" --port "$PORT" --max-restarts "$CONTROL_RESTART_LIMIT"
```

Paths, port and controller restart limit belong to the example environment. The restart limit does not set the experimental attempt cap. By default the wrapper compares the full cohort and recorded scientific fields and prints the `batch-serve` command. It does not verify external weights, environment, component source or runtime health. The framework retains component binding and acceptance checks at execution.

For an authorized new evaluation, append `--execute` to the same command. The wrapper refuses to start with a nonempty `--state`. Use the existing service workflow for recovery. The `ftp1` selector preserves protocol ID `ftp1_policy`. Do not change calibration, shorten windows, relax thresholds, rerun accepted groups or combine attempts to fill gaps. The archive preparation did not exercise the launch branch or qualify a new environment.

## Remaining gaps

Consult the [external asset inventory](external-assets.md) and
[missing materials](../examples/reproduction/missing-materials.json)
before provisioning a new environment. The Python lockfile covers only
part of the Isaac, CUDA, driver and model stack. Confirm redistribution
rights separately for external assets, including FTP-1 and Gemma components.
A hash identifies a file without conferring permission to share it.

The [raw evidence limits](snapshot-metrics.md#raw-evidence-limits) apply
even if all dependencies are available. The archive cannot recover every
original trajectory or bind every group to an exact worker revision.
