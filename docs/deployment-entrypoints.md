# Deployment and collection entrypoints

All commands use the installed `robotactile` package (or this checkout's `src`
on `PYTHONPATH`). No Python helper under an artifact `*-inputs` directory is
required for GPU collection. Artifact directories remain data and evidence.

## Deployment and execution

The existing public CLI is the sole normal deployment/control entrypoint:

```sh
python -m robotactile.cli deploy --config /absolute/batch/deployment.json --output /absolute/batch/deployment-receipt.json
python -m robotactile.cli batch-serve --plan /absolute/batch/queue.json --fleet /absolute/batch/fleet.json --state /absolute/batch/control/batch-state --tokens /absolute/batch/control/node-tokens.json --port "${BATCH_PORT:?set the approved port}" --fleet-status /absolute/batch/control/batch-state/fleet-status.json --recovery-config /absolute/batch/recovery-config.json --max-restarts "${CONTROL_RESTART_LIMIT:?set the approved control restart limit}"
```

These are templates for an explicitly authorized deployment/new execution, not
commands to restart an existing service. Supply the actual approved paths, port,
and explicit restart policy. Preserve any approved `--recovery-config` and
`--historical-source` arguments; do not introduce recovery permissions implicitly.
The port and control-process restart limit must be explicitly set to the approved
values. The latter is not the experiment attempt/retry limit; do not change either
policy while following this template.

`deploy` transfers only the declared package/files; `batch-serve` owns the
coordinator and fleet lifecycle. Neither needs a campaign-specific wrapper.
Historical repair, slot-publication release, PID handoff and dose modification
scripts are not normal deployment entrypoints and are not imported here.
Existing queue, fleet, manifest and retry/accepted evidence remain unchanged.

## Local GPU collector

```sh
python -m robotactile.cli gpu-collect --batch /absolute/batch --interval 30 --connect-timeout 300 --timeout 120
```

Optional `--once` collects one sample per host and returns nonzero on a failed
host. Each host has its own polling interval, login/ready deadline, sample
deadline and bounded exponential backoff. A slow node does not hold the other
nodes' samples. Each completed read is published immediately; errors preserve
the last successful data and timestamp and never manufacture a zero-GPU sample.
Monitoring backoff does not change experiment retries or worker deadlines.

Output and singleton lock retain the existing dashboard contract:

- `BATCH/dashboard/gpu-telemetry.json`
- `BATCH/dashboard/gpu-collector.lock`

The collector periodically follows the `fleet_path` and `fleet_sha256` emitted by
`batch-serve` in `BATCH/control/batch-state/batch-service-status.json`. It checks
the recorded fleet content hash and the manifest's frozen queue hash, and uses
every GPU lane in that queue (including all eight lanes of an eight-GPU owner).
If the status is absent or predates `fleet_path`, it uses the existing
`BATCH/control/launch-receipt.json` identity. A present but inconsistent service
declaration is an error, not a reason to select an older fleet. New standard
deployments need no campaign-specific script to create a launch receipt.
No node IDs, GPU counts, old repository paths, batch names or PIDs are hardcoded.
NVML utilization, memory, UUID and compute/graphics process counts keep the
`robotactile.dashboard-gpu-telemetry.v1` structure. Local request start remains
the conservative timestamp; remote timestamps are retained separately.

For the collector, `active_fleet()` resolves that declared fleet path and checks
its content hash, frozen queue hash and node set. Collection
does not require a live fleet child or fleet-private SSH sockets; telemetry may
continue when the control service is unavailable and is not controller health.
The collector derives host, SSH identity, jump route, remote Python and frozen
UUIDs from that declared fleet; it owns an independent read-only
persistent SSH channel per node through
`robotactile.operations.monitor_channel.MonitorChannel`. It neither borrows nor
closes fleet masters and installs no port forwards. A fleet/host identity change
rebinds only the corresponding monitor channel. Missing control identity is
shown as an error with last-known samples retained; it does not become idle GPUs.
Collection writes only its monitoring outputs; it does not manufacture or update
service status or legacy launch receipts.

`robotactile.operations.fleet_channels.ExistingFleetChannels` is a separate API
for trusted read-only maintenance observations over fleet-owned private masters.
This maintenance API still requires the legacy launch receipt, exact recorded live service argv,
its live fleet child, matching batch paths and private socket ownership.
It is not the GPU collector's transport, not a Python sandbox, and never opens
a replacement master. Callers must supply read-only probe code. The collector's
independent connection avoids a blocked fleet channel freezing GPU telemetry;
it does not repair or restart the experiment controller.

When migrating a running dashboard, replace only its local collector process,
using the same batch path and lock. Do not start a second collector while the
old one holds the lock. Changing the collector does not authorize redeployment,
service handoff, worker restart, accepted-result edits or retry-policy changes.

For portable inputs and the retained adapter examples, see
[deployment examples](../examples/deployment/README.md). The detailed stale-data
and evidence semantics are in [monitoring](monitoring.md).
The complete source-to-execution workflow and required external inputs are in
[reproducible deployment](reproducible-deployment.md).
