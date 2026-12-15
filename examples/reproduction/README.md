# RobTouch snapshot inputs

See [snapshot metrics](../../docs/snapshot-metrics.md) and the
[four-model guide](../../docs/paper-reproduction.md). The correspondence to
the manuscript is unresolved. Keep these historical inputs unchanged.

- `model-lineage.json`: recorded checkpoint/config/code identities and gaps.
- `frozen/*.json`: exact scientific excerpts from existing task protocols, **not executable protocols**.
- `results/*.csv`: measured accepted-only snapshots; no paper-Clean projections.
- `results/provenance.json`: snapshot dates, original report hashes and denominator rules.
- `missing-materials.json`: unprovided assets and evidence limitations.
- `source-state.json`: candidate-source base commit; does not identify all historical executions.

Rebuild the task matrix and model statistics from the archived success counts
using the standard library from a source checkout.

```sh
python3 -B scripts/paper_reproduce.py tables --model all --output ../robotactile-paper-tables
```

The full guide separately documents an explicit `launch --execute` path for an externally
prepared, complete, frozen execution bundle. No execution bundle, credentials, checkpoint
or simulator installation is implied by these metadata files. Original evidence tiers
are preserved. The material preparation did not run an experiment or test suite.
