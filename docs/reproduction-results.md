# Historical results for four models

RobTouch [offline metrics](snapshot-metrics.md) use the accepted counts in the November 2026 archive. See the [benchmark](benchmark.md) for definitions. **These counts cannot reproduce the report’s main table.** The manuscript used a separate integer-percentage matrix corrected by the authors on November 16. Its source campaigns, cell denominators and weights remain unresolved. The offline statistics exclude that matrix.

This compact archive was converted from existing CSV and metrics snapshots without querying remote systems, recounting the experiment database, reading individual rollouts or running new experiments, tests or audits. It records partial progress and grants no authority to launch or repeat experiments.

## Snapshot coverage

Each accepted group contains Clean and all 14 faults for one task and seed. All 15 conditions for a given model and task share the accepted denominator. Unaccepted groups contribute neither failures nor zeros.

| Model | Snapshot (UTC+8) | Tasks | Accepted / planned groups | Unaccepted | Clean macro % | 14-fault macro % |
| --- | --- | ---: | ---: | ---: | ---: | ---: |
| N0-TWAM | 2026-10-26 20:42:42 | 8 | 790 / 800 | 10 | 70.0278 | 64.7946 |
| ACT | 2026-10-28 10:56:33 | 8 | 793 / 800 | 7 | 35.5376 | 21.7063 |
| FTP-1 | 2026-11-12 cumulative | 6 | 527 / 600 | 73 | 59.0474 | 45.9371 |
| N0-VTLA mixed8 | 2026-11-15 10:23:09 | 8 | 135 / 160 | 25 | 52.1354 | 51.0975 |

The first three models come from `reports/robustness-v5-response-v2-20261112`. Its directory date differs from the individual capture times. The report combines 175 historical FTP-1 groups and 352 from the later source ledger. The ledger was not recounted. N0-VTLA uses locally trained mixed8 weights. Their identity relative to the manuscript’s Published clean weights is unconfirmed. Its historical status was 135 accepted, 10 blocked, 6 finalizing, 3 retryable and 6 running. These counts describe only the snapshot.

Macro averages weight supported tasks equally. The fault macro first averages the 14 conditions within each task. The CSV also gives micro averages weighted by accepted condition counts. FTP-1 excludes `grasp_classify` and `insert_HDMI` from its frozen six-task set. The table cannot rank the four models on matched tasks and seeds. No common-seed comparison or significance test was computed.

## Archived inputs

- [measured-task-condition.csv](../examples/reproduction/results/measured-task-condition.csv) contains 450 measured task and condition rows with successes, accepted denominators, planned groups, rates, snapshot dates and source IDs.
- [measured-task-matrix-percent.csv](../examples/reproduction/results/measured-task-matrix-percent.csv) contains 32 rows across four models and eight tasks. Columns cover Clean, F1–F7, T1–T3, C1–C2 and A1–A2 at S5. Two FTP-1 tasks outside its frozen subset remain blank. `partial_snapshot` flags remaining unaccepted groups.
- [measured-model-summary.csv](../examples/reproduction/results/measured-model-summary.csv) lists group counts, gaps and Clean and Noise macro and micro averages.
- [provenance.json](../examples/reproduction/results/provenance.json) records relative source paths, SHA256 hashes of summaries and upstream sources, timestamps, N0-VTLA task protocol SHA256 hashes, exported CSV hashes and limitations.

The long table uses `model,task,condition,n,successes,sr_pct,planned_groups,snapshot,evidence_type,source_id`. Compute `sr_pct = 100 × successes / n` using the accepted count for that task and condition. `planned_groups` describes scope only. Incomplete tasks can have accepted measurements. Matrix blanks denote unavailable tasks and must stay blank.

The frozen protocols retain `evidence_tier=engineering`. Acceptance refers to historical scheduling and aggregation status. It does not establish independent live-rollout qualification or complete retention of raw evidence. `measured_accepted_snapshot` identifies measured summaries without manuscript Clean projections.

The shared contract `examples/protocols/mechanism_driven_v5_response_v2.json` has SHA256 `e2b0346fff4a8f1b5b49d164438ed18e9e3308df39356ed209dac0d57a11ec2c`. Task protocol hashes identify derived configurations separately. Execution requires full frozen manifests, model weights and configuration. See the [fault baseline](noise-baseline.md).

## Clean-normalized projections

The four archived inputs contain measured accepted snapshots only. The separate `official-clean-normalized-excel`, N0-VTLA `official-clean-projection` and negative-drop variants apply local relative drops to manuscript Clean baselines. Their Noise rates are projections. The 73% baseline and other inferred values are excluded from measured results.

The projection assumes relative responses transfer across models or weights. The ratio is undefined when Clean is zero, and values above 100% are invalid success rates. N0-VTLA mixed8 recorded 0/14 for Clean on `lift_bottle`. Its measured rate remains valid even though its Clean ratio is undefined.

## Raw evidence limits

The `permanent-deletion-20261115` receipt records permanent removal of 63 specified artifact directories across 24 A800 batches at 2026-11-15 14:40:46 UTC+8. This included raw accepted outputs, frame and video evidence and raw failure artifacts. Deletion establishes no successful completion and provides no recovery mechanism.

The receipt excludes small ledgers, configurations, summaries, code, weights, local materials and H800 artifacts outside those directories. That exclusion cannot establish complete retention or public access for any model. Summaries and hashes cannot recover deleted frames, videos or complete raw `result` and `group_result` records. The CSV files alone cannot support independent revalidation of every accepted group.

The local `permanent-deletion-20261115/delete-payload.json` defines the scope and `final-deletion-receipt.json` records completion. Provenance references the receipt and explanatory document hashes without copying private host details or deletion scripts. No further deletion occurred during documentation.
