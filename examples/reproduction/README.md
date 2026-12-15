# Historical simulation inputs

These files accompany the [RoboTouch method guide](../../docs/benchmark.md).
The archive contains 30 model–task pairs. The report describes 29. All
exported statistics use the recorded accepted counts, including when a
filter selects the task names from the report.

| File | Purpose |
| --- | --- |
| [model-lineage.json](model-lineage.json) | Checkpoints, configuration, code identity and known gaps |
| [frozen/](frozen/) | Scientific fields from task protocols, with deployment details omitted |
| [results/measured-task-condition.csv](results/measured-task-condition.csv) | Integer counts for Clean and all 14 S5 faults |
| [results/provenance.json](results/provenance.json) | Source hashes, snapshot dates and denominator rules |
| [missing-materials.json](missing-materials.json) | Missing assets and limitations |
| [source-state.json](source-state.json) | Source state when the materials were prepared |

From the repository root, use Python 3.10+ to reconstruct the tables in a
new directory. This path uses only the standard library.

```sh
python3 -B scripts/paper_reproduce.py tables --model all --output ../robtouch-results
```

See [metrics and output columns](../../docs/snapshot-metrics.md) for task
scope, the four dimensions, individual faults and cell-level relative drops.
The archived summaries and matrix are historical references. Original
source labels and paths remain intact to preserve file digests.
The [execution guide](../../docs/paper-reproduction.md) describes the
additional inputs needed for a separate closed-loop evaluation.
