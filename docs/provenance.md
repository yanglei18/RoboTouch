# Source provenance and evidence

## RoboTouch developer preview

The development branch descends from the CVPR-era RoboTactile-next
commit `017689559f0335bc6210d06079c939d573913c83`. The RoboTouch repository
starts a separate distribution history at `e054aff`. Earlier commit IDs
below refer to the historical development repositories. The snapshot
inputs retain their original source identities. See the
[report crosswalk](benchmark.md) for the benchmark and open differences.

This record began on 2026-10-11. The update on 2026-10-14 added surviving migration records and the standalone Git history. It documents source identity and known history. It provides no independent copyright verification, upstream license audit or authorization to publish external models.

## Standalone baseline

The initial standalone commit was `bd34be80f26eb5bc815b02abaddb9cde59fa5951`, tree `3d0ec28306d21895d0442b6781394303701ee6c6`, with message `chore: establish clean standalone baseline`. Track subsequent release preparation through Git diffs and commits. This SHA identifies neither the final candidate package nor an original upstream revision.

Use a checkout with retained Git history to inspect the complete file list and the bytes of a specific file.

```bash
git ls-tree -r bd34be80f26eb5bc815b02abaddb9cde59fa5951
git show bd34be80f26eb5bc815b02abaddb9cde59fa5951:src/robotactile/kernel/constants.py
```

Multiple local source states used package version `0.1.0a3`. Record the exact Git SHA, any uncommitted diff and the SHA256 of the wheel and sdist for each distribution candidate.

## Standalone Git history

The retained commits can be inspected with `git show <SHA>` without the earlier workspace. Each row describes a code change. Release qualification requires separate evidence.

| Commit | Scope |
|---|---|
| `bd34be80f26eb5bc815b02abaddb9cde59fa5951` | Standalone source baseline with existing kernel, adapter and control code |
| `811230749344eb62edbe65391765b7fe3c8bd327` | Portable configuration, provenance and release documentation, and CI definitions |
| `427352b1876e2daae8bcf998c66f5ad65126c48b` | Control RPC and capacity lock waiting |
| `369322c83fcd57de5f4ef493d0bd8452b6610272` | Dynamic fault responses and uint8 normalization baseline |
| `560bad848dfd0ff0889c5828c70d791f5b5e22ba` | Consolidated monitoring, deployment entry points and related control fixes |
| `1162c1f2e8a3d8b16a77bad66f73e684d2ac9e46` | Open-source preparation, publication accounting and independent per-node collection baseline |

Further documentation and control module changes continued from `1162c1f` into a subsequent authorized local baseline commit. That work remained unpublished. A handoff must identify the commit that actually contains the changes. Use `git log --follow -- <path>` and `git show <SHA>:<path>` to follow individual files. These commands cannot recover missing history before the initial commit.

## Historical evidence

The following paths are relative to `paper/` in the maintainer’s workspace. The package excludes these local records and requires none of them for installation or reading. The historical review computed archive SHA256 hashes without running archived code or restoring older configurations.

| Evidence | SHA256 | Scope |
|---|---|---|
| `RoboTactile-next-artifacts/restore-oct04-20261010-v1/source-20261004.tar.gz` | `ab6e6702d6855b144d0e79953dc9e77ed0176f42685984a3c529aa7ede96c055` | Runtime source package dated 2026-10-04 and cited in the 2026-10-10 restoration record. Its README lists 183 files and excludes migration records, the full test suite and documentation. |
| `RoboTactile-backups/20261007-202316-RoboTactile-next-0.1.0a3/RoboTactile-next.tar.gz` | `47d446387465a352afaf5ba44f90bbf03191dd15164ce5fe1376231c881f3a58` | Local snapshot including migration records. The count of 426 files comes from `BACKUP-MANIFEST.json`. The historical review did not unpack the archive again to verify that count. |

The restoration notes explain the missing migration directory. They cannot establish original file-level provenance for every later edit. Subsequent development and cleanup produced the standalone Git baseline.

## Partial coverage of historical source maps

Six JSON files were located under `RoboTactile-backups/20261010-before-oct04-restore-v1/RoboTactile-next/migration/`. They record legacy RoboTactile paths, target paths, hashes and some transformations.

The [normalized excerpts](provenance/historical-source-map-excerpts.json) preserve relative source and target paths, source hashes, recorded target hashes and byte comparisons with the initial Git commit. They omit transformation notes, auxiliary sources, line ranges and other metadata. Unknown sources remain `null`.

The repository also includes the [complete JSON contents](provenance/historical-source-records.json) of all six maps, covering 125 file records with `changes`, `additional_sources`, `source_ranges`, `revisions` and top-level historical notes wherever present. Only JSON formatting changed. The original hashes below identify historical file bytes. The reformatted embedded JSON has a separate byte representation. Both files can be read without access to the maintainer’s backups. The excerpts preserve comparisons and the complete records retain transformation details.

Fields such as `validation`, `quality_cleanup` and old `runs/` paths describe historical work. They imply neither fresh checks nor public access to private artifacts. The historical comparison used the SHA256 of each target path in the initial commit and the recorded `target_sha256` or `revisions[].target_sha256`. The old project source files were not independently rehashed.

| Historical map | Entries | Matching target bytes | Different target bytes | Target absent at baseline |
|---|---:|---:|---:|---:|
| `kernel-source-map.json` | 35 | 16 | 15 | 4 |
| `model-resources-source-map.json` | 12 | 12 | 0 | 0 |
| `model-source-map.json` | 29 | 20 | 0 | 9 |
| `n0-deployment-source-map.json` | 3 | 3 | 0 | 0 |
| `request-source-map.json` | 5 | 4 | 1 | 0 |
| `univtac-backend-source-map.json` | 41 | 26 | 0 | 15 |

Counts apply to individual maps. Adding them cannot establish source coverage or the final working tree state. A match establishes byte equality. A difference alone neither establishes improper origin nor verifies the original source. Coverage remains incomplete for new files, unrecorded transformations and missing targets.

### Original source map SHA256 hashes

```text
571a2f3a27a8db9b472930c3bd804dd8e5bfd36822c05ea1942ac14ac8460f57  kernel-source-map.json
b72d8cdcac1748308f8598d5cd89ccd9f104eab172b0412c6f0e75ae7915f1a2  model-resources-source-map.json
86560532b1624a133ecb27d848005a5065a2af439818f7e26925f9d0bcbc2d24  model-source-map.json
97f7bb83cd7aa81fe154376d2de54e70888f4ba48cf2a691cf9cfe511a4d5629  n0-deployment-source-map.json
b57c882e90403e388df4c1ccb5d565c7e75be7ce6d1cd2d07551d20d42199767  request-source-map.json
66fba3c0f9834e667e366780621809f4e5185367551e19de1e9e5ee353ad8da7  univtac-backend-source-map.json
```

## Historical control archives

Match an archived run against the deployed source SHA256 and the queue,
protocol, factory and runtime pins in its execution receipts. The controller
and worker can have different identities. A branch name alone cannot
identify the code that executed a particular group.

| Archive | SHA256 |
|---|---|
| Original control archive | `63f431253b10e52efd213d4aef027adba6ae4138bdd647fb4c112dda02b30d2b` |
| Single-node compatibility archive | `908654276a52021792c50bf8612663023b0eb128ea8a604c9d3f7d6a950238fc` |
| N0 frozen remote worker | `edd61a0e4f31ea2a663016d87d8cc80e3ec9c4b86214e99f92cfb83b0156bd04` |
| Control package installed on 11673 | `f920aa4ff09fe0b2dc51c80f9a029ef020cc433dd4553473346616523c1a0920` |
| ACT 120 Hz worker/control package frozen before consolidation | `879d07ffb0979dc8af6c0ac2fb25dd5be74f1d2a8558b12f4f1f4d7019153d13` |

See [control lifecycle](control-lifecycle.md#historical-compatibility)
for the interpretation limits of the restored controller.

## Maintenance and attribution

### Control module origins

`_LocalSupervision` in `controller_supervision.py` came from the class of the same name in `src/robotactile/controller.py` at `1162c1f`. The same file supplied `BatchController._attempt_status`, `_cleanup_status` and `_completion` for `controller_reporting.py`. The move preserved method bodies while adjusting modules, type annotations and delegation. It introduced no third-party implementation.

The former `_LocalSupervision` import path and all three `BatchController` methods remain available. The original `snapshot()` invokes reporting in the same transaction and cache order. This change added no scheduling service, database schema or recovery authority.

The existing batch service state also records `fleet_path` so the packaged GPU collector can follow the public launch entry point. `operations/fleet_channels.py:active_fleet()` retains the legacy receipt fallback. These local monitoring changes preserve worker execution, experimental parameters and ledger writes.

### Gaps in provenance

All six maps survive in full but cover only part of the early tree. Documentation cannot recover `source: null` entries, undocumented transformations or lost pre-baseline history. Git records changes after the standalone baseline. The repository excludes upstream code, weights and simulators. See the [third-party notices](../THIRD_PARTY_NOTICES.md) and the [deployment guide](reproducible-deployment.md). Model and data versions need their own records alongside source provenance.

### Baseline committed on 2026-10-14 at `1162c1f`

The previous local commit was `560bad8` (`refactor: consolidate monitoring and deployment entrypoints`). Commit `1162c1f` collected subsequent control and monitoring fixes from the working tree. Neither the earlier commit nor package version `0.1.0a3` identifies the complete fixes. The cleanup preserved them without reverting the kernel, protocol templates or historical artifacts.

`operations/monitor_channel.py` extended the project’s read-only GPU collector. Each node has a persistent SSH connection separate from the fleet-owned maintenance channel. Callers and the UI retain the last successful sample and original timestamp. Failed or stale samples do not count as currently idle GPUs. The existing controller, Publisher and ledger keep terminal package archival accounting separate from GPU execution slots. No scheduler was added and accepted rows were neither migrated nor rewritten.

The accompanying cleanup consolidated documentation, clarified editing and source-package exclusions, corrected collector entry point descriptions and organized collector imports. It involved no tests, builds, server deployments or experiments. Future distribution candidates require the actual commit containing subsequent changes and corresponding package hashes. Private control release archives, one-off repair scripts and execution receipts remain outside the source tree and package. They convey no third-party license rights.

### Monitoring and operations consolidation on 2026-10-13

`src/robotactile/dashboard/` draws on `scripts/paper_experiments/dashboard_coordinator.py`, `dashboard_recorded_metrics.py` and file-based GPU telemetry display code from the earlier RoboTactile project. It includes the original operations dashboard HTML, CSS and JavaScript. Package-local imports preserve exact attempt selection for the central cohort without the old repository’s Python environment or legacy upstream status service. Explicit external configuration supplies historical batches and media outside the package.

Read-only GPU collection and fleet channel reuse in `src/robotactile/operations/` came from the same project’s 100-rollout batch files `*-inputs/gpu_collect.py`, `fleet_channels.py` and earlier NVML sampling code. Hard-coded batches, user directories and nodes were removed. Deployment continues through `deploy` and `batch-serve`. One-off repair scripts, logs and receipts remain at their original artifact locations outside reusable source. The migration included no external models, weights, experimental samples or new third-party runtime libraries.

The local baseline also included earlier changes to controller lifecycle, rendering isolation, admission and separate execution/publication capacity, together with existing related tests. No tests, builds or audits were added or run during that consolidation. The commit provided no release qualification and left active worker archives, scientific settings, accepted records and retry limits unchanged.

[THIRD_PARTY_NOTICES.md](../THIRD_PARTY_NOTICES.md) preserves the permission statement dated 2026-09-28, upstream revisions, license retrieval records and Dream-Tac file-level concerns already present in the initial commit. These statements were carried forward without independent review or upstream access. They remain historical statements and provide no current legal determination.

A source release can disclose this partial history. Incomplete mapping alone does not establish a blanket restriction on distribution. Maintainers remain responsible for the files they distribute, including reviewing specific third-party concerns individually and preserving applicable notices. Any later additions of external code, weights, data or runtimes require their own source, revision, license and redistribution records. Existing hashes cannot replace that review.
