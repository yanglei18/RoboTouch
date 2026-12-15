# Historical RoboTouch evaluation materials

RoboTouch can recompute four historical snapshots from accepted condition counts. **The report’s main table requires a separate source matrix whose lineage remains unresolved.** See the [benchmark](benchmark.md) and [snapshot metrics](snapshot-metrics.md) for the definitions and evidence limits.

The archive was prepared on 2026-11-15 from existing frozen files and summaries without new experiments, tests, audits, deployments or scientific changes. At that point the source was an uncommitted developer-alpha candidate. `source-state.json` preserves the preparation baseline. Git tracks later committed versions.

## Cohorts

| Model and selector | Planned cohort | Accepted snapshot | Weight identity |
|---|---|---|---|
| N0-TWAM / `n0_twam` | 8 tasks × 100 seeds = 800 groups | 790/800 | N0-TWAM serving bundle with task-specific configuration pins |
| ACT / `act` | 8 × 100 = 800 groups | 793/800 | Official UniVTAC `policy_last.ckpt` for each task |
| FTP-1 / `ftp1` | 6 × 100 = 600 groups | 527/600 | Official task-specific FTP-1, step 19999 |
| N0-VTLA mixed8 / `n0_vtla` | 8 × 20 = 160 groups | 135/160 | Locally trained mixed8 / train759, step 160000 |

A group covers Clean and 14 fault conditions for one task and seed. Snapshot times differ across models. See [measured results](reproduction-results.md) for dates and denominators. FTP-1 omits `grasp_classify` and `insert_HDMI`. Keep them outside its macro average. VTLA uses the first 20 of the frozen 100 seeds. A paired comparison requires seed-level records and cannot use the other cohorts’ full 100-seed aggregates. No paired statistics were recomputed.

## Archive contents

| Material | Contents |
|---|---|
| [model-lineage.json](../examples/reproduction/model-lineage.json) | Task checkpoint, configuration and statistics hashes, upstream code and revision, known execution versions, original protocols and evidence paths |
| [Model versions](paper-model-versions.md) | Task weights and version history for each model |
| [frozen/](../examples/reproduction/frozen) | Scientific fields for 30 model-task protocols, including full fault manifests, seeds, condition order, reset pairing, rest hashes and acceptance criteria |
| [results/](../examples/reproduction/results) | 450 measured condition summaries, a 32-row display matrix over eight tasks, model macro and micro averages and source hashes |
| [missing-materials.json](../examples/reproduction/missing-materials.json) | Missing assets, licenses and evidence |
| [source-state.json](../examples/reproduction/source-state.json) | Local preparation commit and uncommitted state, distinct from historical execution sources |
| [paper_reproduce.py](../scripts/paper_reproduce.py) | Standard-library offline export, metadata lookup and a wrapper around the existing `batch-serve` entry point |

Source paths are relative to the authors’ archives and provide no public download URLs. `known_sources` lists versions located so far. It cannot establish which accepted groups used the final version. Distinguish Git commits, source archive SHA256, checkpoint SHA256, protocol file SHA256 and canonical protocol content SHA256.

The `frozen/*.json` excerpts preserve scientific values and original protocol file and content hashes. They omit `component_cases` tied to private paths. These excerpts cannot serve as launch inputs. The archive left historical files unchanged. A separate execution bundle must supply original protocols, requests, factory pins and complete assets.

## Faults and sampling

The [default protocol](noise-baseline.md) uses severity S5 and begins the fault window at frame 1. Its contract file has SHA256 `e2b0346fff4a8f1b5b49d164438ed18e9e3308df39356ed209dac0d57a11ec2c`.

- N0-TWAM uses the frozen N0 60 Hz fault manifests.
- ACT uses the approved `physical_60_to_120hz_v1` derivation.
- FTP-1 copies ACT’s frozen 120 Hz manifests without further retiming.
- N0-VTLA mixed8 uses 10 Hz actions, independent 60 Hz tactile sampling and 120 Hz simulation. It retains the approved first 20 seeds and N0 60 Hz perturbations. Do not retime faults to 10 Hz.

Preserve per-task rest and spatial calibration, operator seeds, dynamics, windows, condition order and acceptance rules. Shared fault definitions allow differences in contact trajectories, exposure, action rates and task success. Screenshots cannot substitute for input evidence.

All 30 task protocols retain **`evidence_tier=engineering`**. These simulation summaries use existing ledger acceptance. They provide no independent `live` qualification. Respect the evidence restrictions of `score` without changing tiers or bypassing validation.

## Offline snapshot export

Run from the repository root with Python 3.10 or later. This path requires no GPU, Isaac, Torch or package installation.

```sh
python3 -B scripts/paper_reproduce.py tables \
  --model all --output ../robotactile-paper-tables
```

The command writes **eight CSV files**, including `snapshot-by-axis.csv`, `snapshot-task-scopes.csv` and `snapshot-task-fault.csv`, plus `RESULTS.md`, `export.json` and `source-provenance.json`. It refuses to overwrite an existing output directory. Replace `all` with `n0_twam`, `act`, `ftp1` or `n0_vtla` for a single model.

The exporter reads `successes` and `n` from the original long table to derive matrices, model summaries, relative drops, task provenance and [additional snapshot metrics](snapshot-metrics.md). Archived short tables remain historical references. Hashes in `source-provenance.json` refer to original files. `export.json` identifies the derived export. The command cannot rescore trajectories, recover deleted observations or create accepted groups.

Inspect the weights, configuration, sources and missing materials for one model with the following command.

```sh
python3 -B scripts/paper_reproduce.py describe --model n0_vtla
```

`sr_pct` uses the accepted task and condition denominator `n`. Exclude unaccepted groups. For the fault macro, average 14 conditions within each task and then weight supported tasks equally. Exclude manuscript Clean projections, clipped drops and the specified 73% Lift Bottle baseline.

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

1. Weights, task assets, normalizers, encoders, rest references and environment images remain outside the source release. Hashes alone cannot establish public availability.
2. Known worker and controller archives and model code pins do not resolve every accepted group. Neither current HEAD nor the final worker SHA can fill historical gaps.
3. `uv.lock` does not cover the full external Isaac, CUDA, driver and model stack. Complete version records and redistributable installers remain outstanding.
4. The authorized 2026-11-15 deletion removed 63 A800 artifact directories across 24 batches, including raw accepted outputs and unique failure evidence. Summaries, protocols, ledgers and partial H800 artifacts cannot restore the deleted frame evidence or establish a complete backup.
5. FTP records `upstream_unspecified` and Gemma-related terms. Other checkpoint hashes also convey no redistribution rights. The project code license does not extend to external weights.

The machine-readable inventory records these gaps. The archive supports snapshot calculations, parameter comparisons and source reuse. Full closed-loop evaluation still requires missing assets and separately authorized environment validation. Archive preparation did not publish code. Branch delivery remained subject to separate authorization.
