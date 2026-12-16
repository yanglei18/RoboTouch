# Control lifecycle and isolation

See [deployment entry points](commands.md) and [monitoring](monitoring.md).
This guide describes source behavior. Establish the behavior of a specific batch
from its frozen artifacts and execution version. See the
[archive identities](../provenance/README.md#historical-control-archives) for source pins.

## Maintenance entry points

| File | Responsibility |
|---|---|
| `controller.py` | Per-lane orchestration, local supervision, publication, status and shutdown |
| `controller_status.py` | Compatibility rules for coordinator terminal reports |
| `supervisor.py` / `guardian.py` | Device and execution lifecycle / actual subprocess lifecycle |
| `publisher.py` / `artifacts.py` | Publication / snapshot storage and capacity accounting |
| `coordinator.py` / `ledger.py` | Serialized central writes and node RPC views / persistent results |

`BatchController` owns the components and shutdown order. `_LocalSupervision`
and status projection reside in `controller.py`. Keep `controller_publication.py`,
`controller_reporting.py` and `controller_supervision.py` available for legacy
callers and outside the restored main loop. Local edits leave remote processes unchanged.

### Publication and concurrency

`BatchController._publications()` consumes Publisher results and submits or
resumes publication under the original binding. Recovery reuses the scheduler,
queue and database.

| Behavior | Entry point | Invariant |
|---|---|---|
| Selection and claim | `QueueLedger.next_job()` / `Coordinator.call()` | Select per lane. The central ledger excludes accepted groups and enforces retry rules. |
| Asynchronous RPC completion | `BatchController._finish_rpc()` | Resume with the same owner and binding. A timeout alone cannot create another attempt. |
| Publication preparation | `BatchController._prepare_publications()` | Convert the reservation after verified cleanup. Bound waits on a full buffer. |
| Submission and ACK | `BatchController._start_publication_calls()` / `_finish_publication_calls()` | Preserve write order, errors and binding. |
| Terminal storage release | `BatchController._release_publication()` | Archive retained artifacts only after a central terminal record. Preserve results. |

Recover commit acknowledgments from ledger terminal state. The restored
QueueLedger and controller use the historical Future-to-calls interface and
wait for pending futures during shutdown. Keep later batched RPC, selection
and accelerated ACK paths separate.

Underscored methods are internal. For model, task and simulator integration,
use the [development interfaces](../extend/engine.md). Control changes must preserve
`call()`, the controller loop, deployment entry points, node checks, locks and
acceptance rules. Recovery leaves timeout, experiment budget and retry authority intact.

## Worker deadlines and supervision

New supervisor executions use `progress_origin=launch_v1`. Before the first
executor launch, persist the progress origin and one-time launch intent together.
Preparation and queueing do not consume the no-progress deadline. Slow or lost
acknowledgments, restarts and repeated launches never reset it. Absolute runtime
starts at preparation. Legacy executions retain their deadlines without migration.
Retries still require ledger, cleanup and exact authorization checks.

Each GPU lane supervises its worker independently of central RPC. Progress read
errors preserve deadline, cleanup and owner checks. Frequent reads cover the
current execution only. Full history remains available explicitly.
`node.local_supervision`, `control_transport` and `publication` describe local
progress consumption, communication and pending acceptance capacity respectively.
Measure task success separately. Missing historical RPC details leave causes uncertain.

## Execution slots, publication and recovery

Execution capacity equals the node GPU count. `max_pending_attempts` limits
the publication buffer separately. After verified cleanup, an idempotent
operation transfers the same reservation from execution to publication. A full
buffer blocks new execution reservations. Existing executions retain their
storage commitments while awaiting promotion. A later controller tick fills
available slots without an extra wake-up path.

Keep disk reservations until central terminal confirmation. Buffer limits and
disk shortages impose bounded backpressure. Maintain isolation even when this
reduces utilization. Only a central terminal ACK removes a retained package
from active byte accounting. Preserve paths, contents and accepted rows.

- `resident_bytes` covers all resident data.
- `archived_bytes` covers retained terminal packages.
- `used_bytes` covers active work.

Archived packages still consume physical disk space when enforcing the free
space floor. Recover accounting from the ledger. Neither directory names nor
GPU usage establish completion.

Resume Publisher work under the same binding without another rollout. Report
copy, hash and validation stages and the last actual progress separately from
heartbeats. Recovery scheduling and `recovery_blockers` share checks for grants,
repeat failures, budgets and evidence. No automatic attempt increase follows.
`terminal=true` means no further work can be scheduled. Only `successful=true`
means every planned group passed engineering acceptance.

### Validation and version changes

Validate one condition at a time. Check original observations, input and action
bindings, noise evidence and task outcomes. Retain only `reset/context` for
cross-condition reset pairing. Reuse verified observation hashes within the
same read only. Apply the identical episode receipt gate once per noise check,
retaining final clean/delivered records, traces and pairing checks.

The persistent Publisher subprocess loads the validator at startup. Switching
versions requires a separately versioned control package and validator identity
with an authorized transition at a publication boundary. Never overwrite frozen
source or inject changes into a running process.

### Active and retired nodes

The fleet's `nodes` determine active membership. The frozen queue retains all
historical nodes and results. `batch-serve` forwards the fleet to `queue-serve --fleet`.
Standalone `queue-serve` without a fleet requires all queue nodes. Retired nodes
cannot claim new work. Existing owners may finish supervision, cleanup and publication.

Terminal verification requires current nodes to stop and retired attempts to
end with matching cleanup receipts and completed publication. A pause flag
cannot establish cleanup. Inspect `lifecycle.active_nodes`, `retired_nodes` and
`retired_unresolved_attempts` for scope. Preserve unknown controller states.

A normal fleet terminal return uses no crash restart budget. Incomplete central
lifecycle evidence yields `queue_terminal_lifecycle_unverified`. Missing, stale
or unconfirmed central terminal reports yield `fleet_terminal_queue_unconfirmed`.
Preserve these outcomes without inferring acceptance, assuming cleanup or
restarting the same fleet to manufacture evidence.

### Central service recovery

`batch-serve` checks endpoint identity with a short, cached `GET /healthz` probe
matching the queue hash. An expired `status.json` alone leaves a healthy endpoint
running. Terminal state still requires a fresh report and `terminal_verified`.

After continuous unavailability beyond readiness, restart only the coordinator
created by this service. Reuse state, ledger, backoff and control restart budget.
Keep the fleet, tunnels and remote workers in place. Budget exhaustion or a
configured failure exit reports failure and follows normal shutdown. Explicit
stops also use normal shutdown. Coordinator recovery adds no scientific attempts
and preserves acceptance and retry checks.

## Pause node admission

Atomically replace `operator-admission.json` under the Coordinator state root
with a regular file owned by the current user and mode `0600`. Use
`robotouch.artifacts.write_json(path, document, replace=True)`. Bind
`queue_sha256` to the current frozen queue.

```json
{"schema":"robotactile.operator-admission.v1","queue_sha256":"<content_hash(plan)>","paused_nodes":{"<node-id>":"<operator-reason>"}}
```

This blocks new selection and first claims on named nodes. Already claimed
work may launch and finish. Workers continue under the same protocol, retries,
attempts and accepted results. Invalid files block new admission while existing
owners continue supervision and publication. The pause persists through terminal
state. Resume by atomically replacing the file with `"paused_nodes":{}` and
all other fields unchanged. Inspect `operator_admission` in `status` and `snapshot`.

## One additional recovery attempt

An explicitly authorized single-group `operator-recovery.json` grant may include
`next_attempt` equal to the number of non-revoked attempts plus one. Bind it to
the latest failed attempt ID, binding hash and failure code. The exception
covers repeat-failure and total-attempt limits once. Preserve global
`max_attempts`, publication, cleanup, GPU health and accepted exclusions.
Creating the next attempt invalidates the old binding.

## Guardian and optional graphics isolation

The Linux container guardian can opt into owner EGL isolation with a private
`graphics-profile.json` in the executor state root. Omitting it preserves defaults.

```json
{"schema":"robotactile.guardian-graphics-profile.v1","node_id":"<node>","campaign_attempt_prefix":"<campaign>-","source_home":"<original-home>"}
```

Only the current UID is supported. Resolve the device minor by full GPU UUID
from `nvidia-smi -q -x`. GPU ordinals cannot substitute for minors. Each attempt
uses a private HOME replacing only the NVIDIA application profile. Existing
entries link back to the original paths and preserve frozen cache overrides.
The helper leaves the original HOME intact, but links permit writes through
to targets and HOME strings and new files behave differently. This provides
no filesystem security boundary.

`graphics-profile-receipt.json` records binding, mask and paths. Before enabling,
drain existing work naturally and verify real frames, clean shutdown and absence
of cross-GPU clients. Neither the receipt nor GPU occupancy proves success.

The guardian handles pre-launch failures, running children and normal completion
through the same lifecycle. Write `reaped` only after reclaiming every child.
`failure.phase/type` preserves the failure stage and reason. Infrastructure
probes skip worker graphics settings. Reaped failed probes return to normal
resource probing without consuming experiment attempts. A lost guardian with
no terminal record remains unknown even on an idle GPU.

During `resource_wait` the controller retains its process, refresh schedule,
backoff and resource budget. Resume filling slots when resources recover.
Use `stop_reason/stop_signal` to distinguish completion, explicit stops and
control errors. Legacy `outcome=interrupted` alone cannot establish a signal.

## Control threads and I/O

Central RPC uses the historical I/O pool and per-lane futures. Local supervision
remains independent. Later batching and caching optimizations are absent, so
throughput and finalization latency may differ.

- Preserve the connection budget while SSH runs. Once SSH exits, including
  status 0, enter normal backoff immediately. Worker deadlines and retry rules stay fixed.
- Read-only `descriptor` and `node_view` initialization requests share 90 seconds
  total. Restore the usual 30-second per-RPC cap after initialization.
- After one status timeout retain the verified private connection temporarily.
  Probe the reverse path with a separate bounded HTTP request before the next
  collection. Only successful HTTP clears the failure timer. A live local mux
  cannot verify remote reachability. After 300 seconds of continuous failure,
  close only the owned master and reconnect with backoff.
- During shutdown cancel only the exact owned forward. Leave other sessions
  and unknown listeners untouched. If the old session is inaccessible and its
  port remains busy, document a separate infrastructure lineage for the same batch.
- RPC already uses gzip. Disable additional SSH compression. Use `ssh -F /dev/null`
  with explicit fleet host, user, port, identity and jump settings. An omitted
  jump port defaults to 22. Preserve host key verification, system MTU and
  shared SSH settings.
- Reserve and release capacity with nonblocking locks. On contention use bounded
  admission backoff or retain confirmed reservations pending release. Later
  polls resume work without adding experiment attempts.

Network failures pause assignments that need central confirmation while the
control loop and local supervision continue. Keep the controller lock during
shutdown until all I/O with side effects has finished.

## Historical compatibility

The single-node controller descends from `63f431253b10e52e`. It retains
the historical supervision, reporting and publication loop with one
writable ledger. A local read-only monitor must never replace that ledger.

The October 2026 restoration reinstated the UniVTAC factory, cadence hook
and qualification runtime from that archive. It retained the historical
depth display buffer aliasing and left the later sensor sampling hook
disabled. See [buffer ownership](../extend/engine.md#tactile-sampling-and-buffer-ownership)
before changing camera processing. The earlier 24-GPU run alone cannot
establish sustained utilization, reset recovery, correct tactile response
or resolution of the ten blocked groups.
