# RoboTouch metrics from archived counts

## What the numbers describe

This release reconstructs the accepted simulation snapshots from October and
November 2026. The [condition counts](../../examples/reproduction/results/measured-task-condition.csv)
provide the only numerical input to the metrics. A row represents one model,
task and condition. Its denominator counts accepted task–seed groups.
Each group contributed one Clean outcome and 14 fault outcomes. A failed
task on an accepted rollout contributes zero successes and one observation.
An unaccepted group contributes neither.

The snapshots cover 30 model–task pairs and 450 condition rows. The
[technical report](../benchmark.md#report-and-archive) describes 29 pairs.
The earlier manuscript table uses a separate, author-corrected
integer percentage matrix dated 16 November 2026. This checkout does not
include that matrix. Its upstream run IDs, exact checkpoints, denominators
and outcome records are unresolved. The VTLA weight descriptions conflict
between the manuscript and its preparation notes.
Keep the measured snapshots separate from manuscript numbers and values
projected onto a reference Clean score. A projection assumes that a relative
drop transfers between settings. It cannot establish a measured success count.

## Snapshot coverage

| Model | Snapshot (UTC+8) | Tasks | Accepted / planned groups | Unaccepted | Clean macro % | 14-fault macro % |
| --- | --- | ---: | ---: | ---: | ---: | ---: |
| N0-TWAM | 2026-10-26 20:42:42 | 8 | 790 / 800 | 10 | 70.0278 | 64.7946 |
| ACT | 2026-10-28 10:56:33 | 8 | 793 / 800 | 7 | 35.5376 | 21.7063 |
| FTP-1 | 2026-11-12 cumulative | 6 | 527 / 600 | 73 | 59.0474 | 45.9371 |
| N0-VTLA mixed8 | 2026-11-15 10:23:09 | 8 | 135 / 160 | 25 | 52.1354 | 51.0975 |

These [archived summaries](../../examples/reproduction/results/measured-model-summary.csv)
weight supported tasks equally. The fault macro averages the 14 faults in
each task before averaging across tasks. The [source records](../../examples/reproduction/results/provenance.json)
give the capture times and file hashes. FTP-1 combines 175 earlier groups
with 352 from the continuation. At the mixed8 snapshot, the remaining
25 groups comprised 10 blocked, 6 finalizing, 3 retryable and 6 running.

| Snapshot | Weight identity | Planned seeds per task | Actual denominator per task |
| --- | --- | ---: | --- |
| N0-TWAM · Oct 26 | Serving bundle with task-specific normalization | 100 | 100 except `lift_can` 90 |
| ACT · Oct 28 | UniVTAC task-specific `policy_last.ckpt` | 100 | 100 except `lift_can` 93 |
| FTP-1 · Nov 12 | Six task-specific checkpoints at step 19999 | 100 | 46–99, excludes `insert_HDMI` and `grasp_classify` |
| N0-VTLA · Nov 15 | Locally trained mixed8, train759, step 160000 | 20 | 10–20 across eight tasks |

The first three models use the planned range 2026101021–2026101120.
Mixed8 uses its first 20 seeds. The [frozen files](../../examples/reproduction/frozen)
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
| `snapshot-by-axis.csv` | Task-equal comparison for each dimension, individual fault and task |
| `snapshot-task-fault.csv` | Within-task comparison for each fault, including both success counts and the common denominator |
| `snapshot-task-scopes.csv` | Model metrics and coverage for three explicit task sets |
| `task-lineage.csv` | Model and task, campaign, snapshot, source ID, checkpoint and protocol hashes, planned seeds |
| `source-provenance.json` | Historical records and digests of the original inputs |
| `export.json` | Selected scope, status of the manuscript match, and hashes of inputs, generator and outputs |

The exporter renders the FTP-1 snapshot label in English. Original metadata
in `source-provenance.json` retains the archived labels and paths. Its hashes
identify source files. Use `export.json` for the derived files.

## Which tasks enter the comparison?

| Scope | Included tasks | How to interpret it |
| --- | --- | --- |
| `archived` | All tasks in each snapshot, 30 model–task pairs | Reconstruct each model's recorded coverage. |
| `report_task_subset` | The 29 pairs named in the report | Excludes `lift_bottle` for mixed8. The local checkpoint and accepted denominators stay in place. |
| `shared_five` | `insert_hole`, `insert_tube`, `lift_can`, `pull_out_key`, `put_bottle_in_shelf` | Compare the same task names across all four models. Seeds and exposure can still differ. |

All three scopes use the same archive. A scope selects rows for analysis.
It cannot recover a missing outcome or identify a different checkpoint.

For example, N0-TWAM has a mean relative drop of **7.47%** across its
eight archived tasks and **3.36%** across the five shared tasks. Its
worst fault changes from A1 to F3. That difference comes solely from
selecting tasks. Always give the task scope alongside a robustness score.

## Calculation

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
- **Dimension drop** averages the individual fault drops in the dimension.
  Averaging the four dimension scores equally would underweight the seven
  Signal Fidelity faults in mRD.
- **Task–fault drop** uses the Clean rate of that task alone. This answers
  questions such as how T3 affects Insert Tube for a particular policy.
- **Worst fault** maximizes the relative drop of the task-equal rate for each
  fault. **Worst task** maximizes the relative drop of each task's 14-fault mean
  relative to its own Clean rate. Ties are retained. Negative drops are preserved.

Zero Clean makes the corresponding relative drop undefined. In mixed8,
`lift_bottle` has 0 successes in 14 accepted Clean episodes. Its measured Clean
rate stays in the macro average. The worst-task drop over all eight tasks is
undefined and the corresponding CSV field stays empty. The model-wide mean
drop is still defined because Macro Clean is positive.

## Reading the fault breakdown

These values are relative drops (%) from the archived task sets, rounded
to two decimal places. Rebuild them by selecting `axis=dimension` from
`snapshot-by-axis.csv`. The headers show how many faults enter each mean.

| Archived model | Availability (2) | Fidelity (7) | Temporal (3) | Context (2) |
| --- | ---: | ---: | ---: | ---: |
| N0-TWAM | 24.14 | 8.40 | −1.94 | 1.70 |
| ACT | 86.63 | 44.67 | 14.26 | 8.06 |
| FTP-1 | 17.92 | 19.76 | 29.92 | 23.47 |
| N0-VTLA mixed8 | −0.15 | 0.83 | 5.19 | 3.40 |

One cell illustrates why it helps to inspect several levels. In
`snapshot-task-fault.csv`, ACT succeeds on **66/100** Clean Insert Tube
episodes and **69/100** under T3. The relative drop is
`100 × (66 − 69) / 66 = −4.55%`. The temporal dimension across all
eight ACT tasks still shows a **14.26%** drop. The cell describes the
observed counts only. Assessing uncertainty in the paired change requires
episode-level outcomes.

## Use the Python API with your own counts

Install the package or set `PYTHONPATH=src` in a source checkout.
Pass one model and one cohort per call. Each task needs `Clean` and every
key in `FAULTS`, each mapped to an integer pair `(successes, n)`. The
example reads only the ACT rows from the bundled archive.

```python
import csv
from pathlib import Path

from robotouch.benchmark import summarize, worst

path = Path("examples/reproduction/results/measured-task-condition.csv")
counts = {}
with path.open(encoding="utf-8-sig", newline="") as source:
    for row in csv.DictReader(source):
        if row["model"] != "ACT":
            continue
        task = counts.setdefault(row["task"], {})
        condition = row["condition"]
        if condition in task:
            raise ValueError("duplicate task and condition")
        task[condition] = (int(row["successes"]), int(row["n"]))

scores = summarize(counts)
print("Mean relative drop (%)", scores.overall.drop)
print("Worst fault (%) and IDs", worst(scores.faults))
print("Temporal integrity", scores.dimensions["Temporal Integrity"])
print("Insert Tube under sensor skew", scores.cell("insert_tube", "T3-s5"))
```

Rates and drops use exact `Fraction` values in percent. For an undefined
drop the API returns `None`. The maximum over a set containing an undefined
drop is also undefined. Ensure that all 15 conditions use the same accepted
episodes before aggregating your records. The API can enforce matching
counts but cannot reconstruct the seed identities from those counts.

## Raw evidence limits

The archived protocols use the `engineering` evidence tier. Acceptance
describes the recorded ledger state. The archive contains measured
summaries and excludes Clean-normalized projections.

On 15 November 2026 the `permanent-deletion-20261115` receipt recorded
removal of 63 artifact directories across 24 A800 batches, including raw
accepted outputs, frame and video evidence and failure records. Smaller
ledgers, summaries and H800 files outside that scope cannot reconstruct
the deleted trajectories or independently validate every group.

## What remains to connect the report

The [weight and protocol pins](../../examples/reproduction/model-lineage.json)
identify the archived tasks. They cannot establish that the manuscript used
the same weights or that every accepted group ran the same worker revision.
Each manuscript row needs its original checkpoint, task set, seed selection,
per-condition numerators and denominators, execution identity and aggregation
rule. Any transformed table needs a separate source and formula.

Keep a recovered cohort in a separately identified dataset. Preserve these
counts and the historical `engineering` evidence tier. A complete simulation
rerun also needs the [external assets](../guides/assets.md) and an execution bundle.
See [known gaps](../../examples/reproduction/missing-materials.json) for the
limitations on per-seed analysis and raw rollout recovery.
