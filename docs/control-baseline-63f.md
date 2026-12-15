# Control baseline 63f and recovery history

## Identifying a run

The 2026-10-19 development candidate built on Git parent `44bf0c8`. It combined
control recovery, single-node support, failure classification, ACT 120 Hz
derivation and read-only monitoring. The 63f prefix identifies an ancestor.
See [Control lifecycle](control-lifecycle.md) for publication capacity and
central recovery behavior in the source tree.

Record the local commit with `git rev-parse HEAD` and inspect it with
`git show --stat HEAD`. For an actual run, obtain the deployed `source.tar.gz`
SHA256 and queue, protocol, factory and runtime pins from its manifest and
receipts. A branch name, version or historical prefix cannot identify remote code.

## Historical archive identities

| Archive | SHA256 |
|---|---|
| Original control archive | `63f431253b10e52efd213d4aef027adba6ae4138bdd647fb4c112dda02b30d2b` |
| Single-node compatibility archive | `908654276a52021792c50bf8612663023b0eb128ea8a604c9d3f7d6a950238fc` |
| N0 frozen remote worker | `edd61a0e4f31ea2a663016d87d8cc80e3ec9c4b86214e99f92cfb83b0156bd04` |
| Control package installed on 11673 | `f920aa4ff09fe0b2dc51c80f9a029ef020cc433dd4553473346616523c1a0920` |
| ACT 120 Hz worker/control package frozen before consolidation | `879d07ffb0979dc8af6c0ac2fb25dd5be74f1d2a8558b12f4f1f4d7019153d13` |

The single-node archive's member history is in
`control/restored-63f-single-node-deployment-20261017/prepare-receipt.json`
among private batch artifacts. Later local monitoring timing changes left
the frozen ACT package intact.

## Control restoration on 2026-10-18

The controller, publication, artifacts and ledger/retry paths already matched
the compatibility archive. Restoration removed later batch-service HTTP health
and recovery branches, the extended coordinator startup read budget and fleet
reverse-channel probing and timeout retention. The `deploy` and `batch-serve`
entry points remained intact. The three-node declaration stayed retired.
Later source versions can differ from this historical installation.

The restored controller kept supervision, reporting and publication in its
main loop. Legacy `controller_publication.py`, `controller_reporting.py` and
`controller_supervision.py` remained outside that loop.

### Constraints specific to that deployment

1. The active fleet used only the eight frozen GPU UUIDs on 11673. Nodes 10723
   and 10742 remained historical entries in the frozen queue.
2. The central service and sole writable ledger moved to 11673. Local launcher
   communication used `transport=local`. Preserve `writer-migrated.json`,
   read-only monitoring and the server ledger. Never overwrite it with local history.
3. Keep exact operator-recovery binding and `next_attempt` semantics, accepted
   exclusions and archived capacity state. Preserve global and group-specific
   grants. A fourth attempt grants no fifth attempt. Retain all 790 accepted
   groups and failure artifacts.
4. Preserve launcher/controller selection under the same `control_dir`,
   process identity checks that avoid signaling exited SSH groups, explicit
   SSH configuration and lazy CLI monitoring imports. No scheduler, state store,
   worker retry or database migration was added.
5. Preserve noise parameters, model identities, protocol, worker and prior results.

### Installation record for 11673

The migration archive changed only `batch_service.py`, `cli.py`, `coordinator.py`
and `fleet.py`. With the central service terminal and all four control locks free,
the deployment receiver installed a separate content-addressed package, kept
the old directory and updated only the first control source path for 11673 in
`central-11673-20261018/fleet.json`. No controller, worker or experiment started.

The adjacent server directory `rollback-control-f920aa4ff09fe0b2/` retained
the original fleet, package, launch declaration and installation receipt.
The local batch record is under
`control/central-migration-11673-20261018/rollback-control-f920aa4ff09fe0b2/`.

All 790 accepted row hashes matched before and after installation. The attempt
count stayed at 866. Queue, node plan, recovery grants, operator files, migration
guard and read-only dashboard configuration remained unchanged. Installation
provided no runtime validation, fifth retry or new launch receipt.

## Local restoration on 2026-10-19

To recover the historical 24-GPU implementation, maintainers restored
`integrations/univtac_backend/factory.py`, `hooks/cadence_ee.py` and
`qualification_runtime.py` from 63f. This removed later sensor sampling hooks,
reset stack diagnostics and added acceptance messages. The separate
`hooks/sensor_sampling.py` remained in backup and diagnostic artifacts only.
Read-only failure displays and single-writer support stayed in place.

The restored input path retains historical depth display buffer aliasing.
Camera clipping, gel calibration and noise parameters were unchanged.
The local restoration involved no server connection, deployment, launch,
retry or Git reset. The candidate had no test, build or extra audit in this
step. The historical 24-GPU record cannot establish sustained utilization,
reset recovery, tactile response or resolution of the ten blocked groups.
End-to-end reproduction remained unverified.

## Private backup references

These maintainer archives include Git state and uncommitted changes.

- `RoboTactile-backups/20261018-before-63f-control-Yuv2sE/checkout-with-git.tar.gz`
- `RoboTactile-backups/20261019-before-24gpu-code-0ChTDB/checkout-with-git.tar.gz`

The October 18 backup excluded environments, caches and external `runs` targets.
Its `rollback-manifest.json` records before/after hashes for three control files.
Keep batch directories, ledgers, deployment declarations and full historical
artifacts outside the source distribution.
