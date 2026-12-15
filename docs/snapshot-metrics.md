# Reconstructing RobTouch results

## What the numbers describe

This release reconstructs the accepted simulation snapshots from October and
November 2026. The [condition counts](../examples/reproduction/results/measured-task-condition.csv)
provide the only numerical input to the metrics. A row represents one model,
task and condition. Its denominator counts accepted task–seed groups.
Each group contributed one Clean outcome and 14 fault outcomes. A failed
task on an accepted rollout contributes zero successes and one observation.
An unaccepted group contributes neither.

The snapshots cover 30 model–task pairs and 450 condition rows. The manuscript
describes 29 pairs. Its immediate source is a separate, author-corrected
integer percentage matrix dated 16 November 2026. This checkout does not
include that matrix. Its upstream run IDs, exact checkpoints, denominators
and outcome records are unresolved. The VTLA weight descriptions conflict
between the manuscript and its preparation notes.
Keep the measured snapshots separate from manuscript numbers and values
projected onto a reference Clean score. A projection assumes that a relative
drop transfers between settings. It cannot establish a measured success count.

| Snapshot | Weight identity | Planned seeds per task | Actual denominator per task |
| --- | --- | ---: | --- |
| N0-TWAM · Oct 26 | Serving bundle with task-specific normalization | 100 | 100 except `lift_can` 90 |
| ACT · Oct 28 | UniVTAC task-specific `policy_last.ckpt` | 100 | 100 except `lift_can` 93 |
| FTP-1 · Nov 12 | Six task-specific checkpoints at step 19999 | 100 | 46–99, excludes `insert_HDMI` and `grasp_classify` |
| N0-VTLA · Nov 15 | Locally trained mixed8, train759, step 160000 | 20 | 10–20 across eight tasks |

The first three models use the planned range 2026101021–2026101120.
Mixed8 uses its first 20 seeds. The [frozen files](../examples/reproduction/frozen)
record the planned seed lists. Counts cannot recover which individual seeds
were accepted in a partial task, or the outcomes for each seed. Avoid
paired tests or a single model ranking from these aggregates.

## Rebuild from the source checkout

```sh
python3 -B scripts/paper_reproduce.py tables --model all --output ../robtouch-results
```

Choose a fresh output directory outside the checkout. For one model use
`n0_twam`, `act`, `ftp1` or `n0_vtla`. The command binds the archived count
file to its recorded SHA-256, reads the matching source and protocol metadata,
and requires 15 distinct conditions with equal positive denominators per task.
It does not read the archived summary or matrix to compute the outputs.

| Output | Meaning |
| --- | --- |
| `RESULTS.md` | Per-task matrix with observed and planned denominators |
| `measured-task-condition.csv` | Selected archived counts with the original display percentages |
| `measured-task-matrix-percent.csv` | Reconstructed percentages with coverage status and blank unsupported tasks |
| `measured-model-summary.csv` | Task-equal and sample-weighted percentages and group counts |
| `snapshot-relative-drops.csv` | Mean and worst relative drops, ties and undefined tasks |
| `task-lineage.csv` | Model and task, campaign, snapshot, source ID, checkpoint and protocol hashes, planned seeds |
| `source-provenance.json` | Historical records and digests of the original inputs |
| `export.json` | Selected scope, status of the manuscript match, and hashes of inputs, generator and outputs |

### Calculation

For each task and condition, compute the success rate from integer counts as
`100 × successes / n`. Off-policy estimates, missing groups and external Clean
references never enter that ratio. The command retains exact fractions for
the task means and relative drops until display.

- **Macro Clean** averages task Clean rates with equal task weights.
- **Macro Faults** averages the 14 fault rates per task, then averages tasks equally.
- **Micro Clean** pools successes and denominators. **Micro Faults** pools all
  fault cells, counting 14 observations per accepted group.
- **mRD** is `100 × (Macro Clean − Macro Faults) / Macro Clean`. Equivalently,
  average the 14 relative drops computed with the same Macro Clean denominator.
- **Worst fault** maximizes the relative drop of the task-equal rate for each
  fault. **Worst task** maximizes the relative drop of each task's 14-fault mean
  relative to its own Clean rate. Ties are retained. Negative drops are preserved.

Zero Clean makes the corresponding relative drop undefined. In mixed8,
`lift_bottle` has 0 successes in 14 accepted Clean episodes. Its measured Clean
rate stays in the macro average. The worst-task drop over all eight tasks is
undefined and the corresponding CSV field stays empty. The model-wide mean
drop is still defined because Macro Clean is positive.

## What remains to connect the manuscript

The [weight and protocol pins](../examples/reproduction/model-lineage.json)
identify the archived tasks. They cannot establish that the manuscript used
the same weights or that every accepted group ran the same worker revision.
Each manuscript row needs its original checkpoint, task set, seed selection,
per-condition numerators and denominators, execution identity and aggregation
rule. Any transformed table needs a separate source and formula.

Keep a recovered cohort in a separately identified dataset. Preserve these
counts and the historical `engineering` evidence tier. A complete simulation
rerun also needs the [external assets](external-assets.md) and an execution bundle.
See [known gaps](../examples/reproduction/missing-materials.json) for the
limitations on per-seed analysis and raw rollout recovery.
