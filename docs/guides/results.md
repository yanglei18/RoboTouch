# Reading a local RoboTouch run

Open the `report.html` link printed after [evaluation](README.md).
You can read the page offline. Start with **Matched**, then compare
**Clean success** and **Faulty success**. The worst fault is the one with
the largest relative drop. Ties are shown together. If no groups match,
the report shows dashes and keeps the episode diagnostics. The links on
the page open the CSV and JSON files in the same folder.

Check the mode and coverage before comparing scores. `synthetic` uses the teaching setup. `custom` marks an
exploratory task with user-supplied inputs. `frozen_local` uses the frozen
task protocol. All three are local results, separate from campaign acceptance.

Read an existing run with `robotouch report --input robotouch-output/first-run`
or load the saved files in Python.

```python
from robotouch import Results

results = Results.load("robotouch-output/first-run")
print(results.summary()["coverage"])
print(results.report_path)
results.export("robotouch-output/shared-report")
```

Export copies six report files to a new directory. The original run keeps
the [checkpoint](resume.md) and any [recording](replay.md). To share the
interactive replay, copy the whole original run folder. Loading or
exporting a report starts no new episodes.

## Files in one run directory

| File | Contents |
| --- | --- |
| `config.json` | Run configuration, model, requested tasks, seeds and protocol identifiers |
| `per_seed.csv` | All supplied episode rows in input order, including skips, errors, duplicates and unexpected groups |
| `per_task.csv` | One row per planned task and condition, with integer successes, matched denominator, success rate and relative drop |
| `per_fault.csv` | One row per S5 fault with task-equal Clean and faulty success rates and relative drop |
| `summary.json` | Coverage, exclusions, per-condition counts, task, fault, dimension and overall metrics, including all worst-case ties |
| `report.html` | Self-contained view with rates and drops rounded to two decimal places |

In `config.json`, `default_contract_sha256` identifies the packaged fault
definitions. Look under `tasks` for each task's actual profile, protocol
digest, ordered conditions, seeds, per-manifest timing and rest digest.
Use these task records to distinguish runs at different sensor rates.

## Which episodes count

For each requested `(task, seed)`, the exporter requires exactly one Clean
row and one row for each of the fourteen S5 faults. Every row must have
`status=ok` and an eligible outcome. Only `success` adds a hit.
`task_failure`, `timeout`, `early_stop` and `policy_invalid_action` count
as unsuccessful episodes. A missing, duplicate, unknown, skipped, crashed
or otherwise ineligible condition excludes the entire group.

Use `summary.json` → `exclusions` to look up reasons by task and seed.
`per_seed.csv` preserves the runner's fields without adding a group flag.
An individually valid row can belong to an excluded group. A completely
missing group appears in the exclusions without invented episode rows.

| `status` | How to interpret it |
| --- | --- |
| `ok` | The local episode has eligible evidence. Inspect `outcome` for task success. |
| `not_triggered` | The validator reported only inactivity or missing contact, unloading or release samples. |
| `invalid_delivery` | Delivery is missing or failed other checks. See `validation_codes`. |
| `missing_evidence`, `invalid_terminal` | Required observations, input receipts or an eligible terminal state are missing. |
| `skipped` | The Clean reference was unavailable. No fault episode ran for this row. |
| `execution_error`, `cleanup_error` | The runner stopped and exported partial evidence. See `error` and the original Python exception. |

`changed_queries` counts query-time differences in clean and delivered
observation digests. `affected_records` comes from the delivery validator.
Neither measure establishes the size of the effect on model activations.
The exporter stores scalar receipts and identities. Raw images and model
tensors stay out of the report.

`coverage.groups` counts planned groups. It equals `included_groups` plus
`excluded_groups`. Groups outside the plan are reported separately in
`unexpected_groups` and labeled `outside_plan` in the exclusions.
Tasks with no complete groups have zero denominators and appear in
`coverage.omitted_tasks`. Aggregates cover only the remaining tasks.
With no complete groups, overall rates and drops are undefined.

## Reading the numbers

All rates and drops are percentages. Each task uses the same matched seeds
for all fifteen conditions. Each included task has equal weight regardless
of its seed count. The overall faulty rate averages the fourteen fault rates
equally. Dimension rates average the faults within each dimension.

Relative drop is `100 × (Clean − faulty) / Clean`. Negative values indicate
improvement. Overall mRD uses the overall rates. Fault wRD and task wRD
are the largest drops across faults and tasks respectively. A zero Clean
rate leaves the corresponding drop undefined. If any member of a worst-case
comparison has an undefined drop, its wRD is also undefined. JSON uses
`null`, CSV uses an empty cell and HTML shows a dash. Clean itself has no
per-condition drop.

The runner calls `robotouch.sdk.report.export_results(directory, rows, config)`
once for a single model and mode. It returns the contents of `summary.json`
and requires an existing empty directory for a one-shot run. With checkpointing
enabled, only the runner's `progress.jsonl` may be present before export.
Each output file is created exclusively to protect earlier results.
