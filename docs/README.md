# RoboTouch documentation

**New here?** [Run the CPU example](../README.md#quick-start) to generate a
report without a simulator. If you already have a trained policy, go to
[GPU setup](../README.md#gpu-setup) and [connect your model](../README.md#evaluate-your-model).

## Run an evaluation

| I want to… | Start here |
|---|---|
| Call RoboTouch from Python | [Minimal API examples](../README.md#python-api) · [CLI and Python options](local-runs.md) |
| Try a released policy | [ACT on Insert Hole](../README.md#try-a-trained-policy) · [FTP-1 and N0-TWAM](../examples/real_task/other_models.md) |
| Adapt an existing predictor | [One-file adapter](../README.md#evaluate-your-model) · [PyTorch checkpoints](../examples/real_task/README.md#connect-a-pytorch-checkpoint) |
| Compare Clean with all 14 faults | [Run a complete group](evaluate-all.md) · [Resume a local run](resume.md) |
| Inspect outcomes and failures | [HTML, JSON and CSV fields](result-export.md) · [Record and compare replays](replay.md) |

## Understand the faults

- [Benchmark design](benchmark.md) explains matched initial states and which inputs change.
- [Fault atlas](fault-atlas.md) shows all 14 faults on a recorded trajectory.
  [Interactive previews](visualize.md) let you step through a synthetic example.
- [Fingertip RGB API](data-format.md) explains array layout, sensor order and rest references.
- [Fault mechanisms](fault-models.md) gives the schedules and optical equations.
  [Default protocol](noise-baseline.md) defines timing, seeds and sampling rates.

## Extend the benchmark

| Component | Guide |
|---|---|
| Policy | [Observation and action callbacks](policy-adapter.md) · [Stateful PyTorch policies](pytorch.md) |
| Environment | [Implement a simulator adapter](custom-task.md) |
| Engine and operators | [Code map](code-map.md) · [Extension points](development.md) |
| Batch evaluation | [External assets](external-assets.md) · [Deployment guide](reproducible-deployment.md) · [Entry points](deployment-entrypoints.md) |
| Operations | [Read-only monitoring](monitoring.md) · [Controller and worker lifecycle](control-lifecycle.md) |

## Reproduce or maintain a release

- **Archived results** · [Reproduction guide](paper-reproduction.md) · [Snapshot counts and metrics](snapshot-metrics.md)
- **Model inputs** · [Model revisions and checkpoints](paper-model-versions.md) · [N0 image normalization](n0-input-normalization.md)
- **Source and distribution** · [Provenance](provenance.md) · [Release guide](release.md) · [Contributing](../CONTRIBUTING.md)
