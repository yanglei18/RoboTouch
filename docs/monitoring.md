# Standalone monitoring

The [RoboTouch guide](benchmark.md) defines the fault names. The dashboard
can also display historical profiles. Interpret timing and dose using
the selected group's manifest. For example, the 85% erasure target for
A2 applies to the full window in the default protocol. A short episode or a
subsampled preview may show a different fraction.

The read-only dashboard runs from this package. It reads coordinator status and
accepted Ledger publications directly and reads GPU telemetry from the local
file named by the service configuration. No legacy repository, model import,
SSH probe, upstream HTTP service, or port 8876 is required.

```sh
python -m robotactile.cli dashboard \
  --service-config /path/to/campaign/dashboard/service.json \
  --coordinator-config /path/to/campaign/dashboard/bridge.json \
  --host 127.0.0.1 --port 8878 \
  --input-previews-dir /path/to/input-previews
```

The Python integration is `robotactile.dashboard.server.add_arguments(parser)`
and `run(args)`; `main(argv=None)` is also available. No additional dependency is
needed for serving the dashboard. Run it from an installed package or with its
`src` directory on `PYTHONPATH`.

## Configuration and evidence

The live closed-loop count is exposed as `rollout_activity` and shown separately
from ledger `running` claims and GPU process occupancy. The adapter matches each
selected attempt and binding to its exported execution, requires a live worker
and fresh `actions_committed` progress, and excludes initialization, reset,
closing and publication. Progress age uses clocks from the same node plus the
snapshot age; the display freshness limit is at most 90 seconds. This is a
recent-action observation, not an instantaneous hardware measurement.

Partial coverage shows a confirmed count plus unknown entries. Stale or missing
progress is never presented as zero active simulations. An unused historical
node does not invalidate current nodes, while central live claims without a
matching node report remain unknown. The page refreshes every five seconds;
remote collection keeps its configured interval and can be delayed by transport.

The bridge has a nonempty `coordinator_snapshots` array. Each source specifies
`integration`, `campaign_id`, `path`, `current`, and optionally `ledger_path`,
`metrics_scope`, `model`, `workspace_id`, `stale_after_s`, and
`remote_refresh_seconds`. Paths can be absolute or relative
to their configuration file. There may be one current source per integration;
other sources remain individually selectable historical campaigns.

### Remote central coordinator: JSON-only local mirror

For a remote central writer, omit `ledger_path` from the current bridge source,
set `path` to an independent local monitor mirror (for example,
`control/remote-central-mirror/status.json`), and set `remote_snapshot_command`
to an argv array for a read-only SSH export. The remote command is:

```sh
python -m robotactile.dashboard.remote_snapshot \
  --status /remote/central/batch-state/status.json \
  --ledger /remote/central/batch-state/ledger.sqlite \
  --campaign-id CAMPAIGN_ID
```

Use the actual remote Python environment and package `PYTHONPATH` in the SSH
command, with ordinary shell quoting. `remote_snapshot_command` is a trusted
operator configuration, for example `["ssh", "-o", "BatchMode=yes", "HOST",
"REMOTE_READ_ONLY_EXPORT_COMMAND"]`; never configure a service start or recovery
command here. Existing `remote_snapshot_command` configurations remain compatible.
SSH commands automatically reuse one monitor-owned persistent connection through
`MonitorChannel`; they neither borrow fleet/GPU connections nor create experiment
port forwards. The remote side runs only an in-memory read-only request loop that
invokes the original frozen exporter; it deploys no package and changes no worker.
Non-SSH commands retain their original one-shot execution.

The exporter reads the remote status/cohort and opens the ledger read-only using
the existing recorded-metrics reader. It emits gzip-compressed JSON containing the original
status, full cohort, SR metrics, and failure diagnostics. It never writes the
ledger, retries workers, or starts services. The local monitor does not copy or
open a local scientific ledger. GPU telemetry still uses the separately
configured read-only collector and its original timestamps.

Existing dashboard requests trigger at most one background pull. The default
interval after a completed pull is 60 seconds; `remote_refresh_seconds` sets this
interval, not a guaranteed network sampling rate. Connection/export waits remain
180 seconds and do not change experiment deadlines or retry limits. Connection
failures use the GPU collector's exponential backoff: starting with
`remote_refresh_seconds`, double the delay up to `max(remote_refresh_seconds, 300)`
seconds; success resets the delay. An invalid connection is reclaimed only by
closing its monitor-owned SSH process; the next request reconnects. Monitor exit
cleans up its own connections. API reads do not wait for the pull and no separate
synchronization daemon is needed. Compressed input
is limited to 8 MiB and decompressed JSON to 64 MiB before parsing.
The mirror is replaced atomically only after a valid campaign summary arrives.
Failed pulls preserve the last successful data and explicitly mark it stale;
source observation timestamps are never changed to transfer time. Restarting
the monitor also marks retained data stale until a new successful pull. The
export fails when the source or its recorded metrics are unavailable, preserving
the previous local summary. The persistent SSH channel carries gzip as base64
inside JSON messages with a matching `request_id`; campaign validation and the
size limits above still apply. Non-SSH stdout remains the exported gzip bytes.
The local mirror is ordinary uncompressed JSON.
Historical bridge sources and the existing local ledger backup remain separate.

`stale_after_s` sets the allowed source-snapshot age (default 30 seconds).
For SSH mirrors, choose it to include the pull interval and normal transfer time;
otherwise a successfully refreshed snapshot can repeatedly appear stale during
ordinary operation. For example, an individual bridge source may use:

```json
{
  "remote_refresh_seconds": 15,
  "stale_after_s": 120
}
```

These are monitor settings only. They do not change source timestamps, worker
deadlines, retry limits or the separate GPU freshness rule. Read failures remain
explicit errors even while the retained snapshot is younger than this threshold.
For ACT exports, also pass `--integration act --model "ACT UniVTAC"`; the exporter
defaults to N0-TWAM and must not silently relabel a different model's cohort.

Optional `--history-snapshot /path/to/monitor-before-consolidation.json` reads a
saved dashboard `/api/status` response once at startup. Campaigns already named
by the bridge are excluded; remaining campaigns are appended as static history,
forced stale with no live host/runtime telemetry. Their metrics retain their
original evidence scope and never contribute to current-campaign counters or
selection. The archive remains external to Git. No upstream is contacted.

The service configuration requires `gpu_snapshot_file`,
`gpu_snapshot_campaign_id`, and `gpu_hosts` (each has `name` and
`expected_gpu_count`). Optional fields are `gpu_refresh_seconds` (default 30)
and `pinned_n0_campaign_id`. GPU and pinned campaign identities must refer to
current coordinator sources. GPU telemetry uses the existing
`robotactile.dashboard-gpu-telemetry.v1` format; its collector runs separately.
Samples older than 90 seconds, or followed by a failed read, remain visible as
dated last-known measurements. They are excluded from current occupancy totals;
hosts without a valid sample show unknown values, never inferred idle GPUs.

`python -m robotactile.cli gpu-collect --batch /path/to/campaign` follows the
fleet path and hash in `control/batch-state/batch-service-status.json` for node
addresses, identity files, jump hosts and GPU UUIDs. The public `batch-serve`
entrypoint writes this declaration; no private launch wrapper is needed. Older
status files without `fleet_path` retain the `control/launch-receipt.json` fallback.
Both routes check fleet content, frozen queue and node identity. A conflicting
new declaration is not silently replaced by an old receipt.
It owns a separate read-only SSH connection per node; it neither borrows
nor closes fleet masters, and creates no experiment port forwards. After a
ready handshake the connection stays open for NVML requests, avoiding repeated
logins. Collection validates the declared fleet and frozen queue, but does not
require the fleet service to remain alive; fresh NVML telemetry is not evidence
that control, publication or task success are healthy. Each host has at most one
outstanding read and an independent polling
interval (default 30 seconds), login/ready timeout (`--connect-timeout`, 300
seconds), sample timeout (`--timeout`, 120 seconds), and exponential failure backoff (30, 60,
120, 240, then 300 seconds by default). A slow host does not delay other hosts.
Every completed read immediately updates the atomic local snapshot. Failures
preserve the last successful measurements and original sample time, alongside
the latest error and next retry time. Last-known samples also survive collector
restarts. Age uses the conservative local sample-request start **after** the
SSH ready handshake, with a matching request ID. Slow login time is not sample
age; delayed replies remain conservative and stale data is never re-dated.
Remote clock skew does not make a sample fresh. Stopping the collector closes
only its own SSH processes and read-only NVML readers, never fleet or workers.

After a central-writer migration, `gpu-collect --batch BATCH --fleet FLEET` can
use an explicit read-only fleet mirror inside that batch. Its queue hash and
nonempty node subset must still match the frozen queue. This does not create a
launch receipt, enable retired nodes or restart the experiment.

`metrics_scope: frozen_cohort_task` preserves the existing descriptive
task/condition aggregation across the explicitly frozen cohort. Only the
cohort-selected runtime attempt contributes. Accepted facts come from a
read-only SQLite connection; the same-seed eligible Clean/condition pairs define
SR and delta denominators. Delivery acceptance, recorded task success, and
scientifically validated results remain distinct. Stale coordinator snapshots
keep their source timestamps and stale markers; verified terminal snapshots
remain historical terminal evidence.

The server exposes `/api/status` (complete current/history workspace payload),
`/api/metrics`, `/api/events`, and `/api/health`. Metrics/events default to the
selected current campaign and accept `?campaign_id=...` for a historical source.
Health `ok` reports API availability; `stale`, `error`, and `gpu_errors` report
evidence availability separately. Coordinator sources currently supply no
artifact-event timeline, so events remain empty and ETA stays unavailable.
Remote `execution_progress` configurations are rejected explicitly.

The failure panel separates execution completeness, sensor input evidence, and
noise validation classification. An attempt-bound
`attempt-failure-diagnostics.json` sidecar beside the status file can supply
optional `execution_evidence` (`status`, `completed_conditions`,
`expected_conditions`, `published`, `reason`) and `sensor_input_evidence`
(`status`, `label`, `reason`, `scope`, `conditions`, `freshness`) objects.
Historical input evidence uses `scope: failed_conditions` and explicitly names
those conditions; it does not describe the remaining conditions. Static Clean
RGB supports missing optical variation only, not stale frames or physical
contact absence; without frame freshness evidence, use `freshness: unknown`.
Depth-derived contact phase and RGB response are separate observations.

Sidecars must match campaign, attempt, task, seed and binding hash. Inline
failure details override overlapping diagnosis fields, while retaining bound
sidecar execution/input evidence that they omit. Missing evidence stays unknown.
Noise categories distinguish missing prerequisites, specific implementation or
delivery constraint inconsistencies (not confirmed code defects), missing
artifacts, mixed failures and unknown causes. `OPERATOR_SIGNATURE_MISMATCH`
alone cannot establish an implementation defect. These fields are explanatory:
original failure codes, recovery state, retry policy and accepted gates remain
unchanged. Complete execution or publication does not imply noise acceptance.

## Execution and publication capacity

`publication.recent_phase_seconds` retains the latest 32 completed publisher
outcomes in controller memory, including binding hash, error type and cumulative
monotonic seconds for each reported phase. Timing begins when the publisher
receives the spec; it excludes outbox waiting and the central Ledger ACK.
`commit` denotes the ArtifactStore commit. These observations are diagnostic,
not acceptance evidence, and reset when the controller restarts.

Local progress acknowledgement applies only to future workers launched with
the updated worker implementation. Current frozen workers retain the existing
central progress fallback; a controller-only update does not change their code.

GPU execution slots and publication reservations have separate counters. In the
restored control baseline, a full publication buffer also blocks new execution
reservations; free GPU slots alone do not guarantee admission. Completed workers
promote only after verified cleanup, retaining the original byte promise while
the buffer is full. The controller continues ordinary backfill when the existing
capacity and resource gates permit it; monitoring does not bypass those gates.

After the terminal coordinator acknowledgement, package bytes leave the active
execution/publication budget. All historical payload, paths, manifests and
accepted rows remain unchanged. Capacity telemetry distinguishes `used_bytes`
(active working storage), `archived_bytes` (retained terminal packages), and
`resident_bytes` (both). The physical free-space floor and outstanding worker
output promises always include the space occupied by historical data. Recovery
reconstructs archive bookkeeping from original terminal ledger facts; it never
infers acceptance from a directory name or GPU occupancy.

## External preview assets

Packaged static source contains the UI and explanatory fault guide. No campaign
artifacts, Ledger database, GPU samples, frozen diagnostic JSON, or preview media
are bundled. The old fixed recovery diagnostic panel is removed.

`--input-previews-dir ROOT` serves only `/input-previews/...` from that directory.
The existing frontend expects `ROOT/<campaign_id>/index.json` and its referenced
relative preview manifests/images. If existing indexes use symbolic links, their
resolved targets must also be inside ROOT. Choose their common preview directory
as ROOT; do not point this option at the whole repository or campaign tree.

`--fault-samples-dir ROOT` optionally mounts `/fault-samples/...` for the legacy
sample catalog. Both mounts accept JSON and image/video extensions only. Path
traversal, symbolic links escaping the selected root, and directory listing are
blocked. Missing optional assets return 404 and the UI reports unavailable
previews. This server has no authentication; the default bind is loopback.

## Migration scope

The coordinator projection, recorded-metrics reader, GPU file reader, and static
UI were consolidated from the existing project dashboard. The cohort attempt
selection fix is retained. No experiments or stored artifacts are changed by
this service. Automated tests and additional audits were intentionally not run
for this consolidation, per the task instruction.
