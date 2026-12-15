# RoboTouch releases

RoboTouch uses the separate [yanglei18/RoboTouch](https://github.com/yanglei18/RoboTouch)
repository. The initial snapshot was a private development preview. Its historical
source baseline is `017689559f0335bc6210d06079c939d573913c83`, tagged locally as
`cvpr-20261115` in the original repository. The standalone snapshot excludes the
original commit history and local tags.

## v0.1.0a4 · Local evaluation preview

Start with [the CPU example](../README.md#quick-start) or
[run ACT](../examples/real_task/README.md#check-one-seed-with-the-released-act-model)
on an existing UniVTAC installation. The checkout includes a portable
120 Hz task bundle for eight tasks. The installer recognizes matching
original task files as well. Downloaded ACT weights and machine-specific
manifests stay outside Git. Each invocation of `scripts/run_act.py`
selects one task and defaults to one seed. Use `--full` for 100 seeds.

This software preview does not establish reproduction of the technical
report's main table. See [snapshot metrics](snapshot-metrics.md) for the
remaining source and model identity questions.

### What was checked for this preview

On an A800 host with the simulator stack installed, a fresh Kit Python
environment installed RoboTouch from local wheels. The task installer
loaded all eight protocols and matching tactile references. ACT preparation
completed for Insert Hole using existing weights. This check stopped before
simulator launch. The online installer, automatic weight downloads and full
eight-task evaluation have not been exercised end to end for this release.

The [portable ZIP](../resources/RoboTouch-120Hz-tasks.zip) has SHA-256
`b2313d5c0defa70b09ae8a370733d3867c8dcc0f4e12edc46ff12b9a3693efe4`.
It accompanies the Git checkout. A source export without this ZIP retrieves
it from the version tag at first use. For offline use, provide a local copy
with `python scripts/prepare_assets.py --all --source /path/to/RoboTouch-120Hz-tasks.zip`.

## November 2026 candidate

The 2026-11-15 handoff preserved local changes as a source candidate. Preparation
included no tests, builds, network audits, experiments, tagging, deployment or
publication. See Git for subsequent revision history. The package metadata
`0.1.0a3` is historical. Choose an unused version for a formal release.

## Materials for reviewers

- Start with the [README](../README.md), [code map](code-map.md),
  [external assets](external-assets.md) and [contributing guide](../CONTRIBUTING.md).
- [Paper reproduction](paper-reproduction.md) covers four model revisions and
  weight pins, configuration excerpts for 30 tasks, 450 measured condition
  summaries, table export and missing inputs for closed-loop reruns.
- The shared kernel, protocols, adapters, control, monitoring and result readers
  cover N0-TWAM, ACT, FTP-1 and N0-VTLA. The N0-VTLA mixed8 weights were trained
  locally. The optional Dream-Tac adapter falls outside this formal evaluation.
- Use the [default RoboTouch protocol](noise-baseline.md) for formal runs.
  Preserve historical templates, namespaces, factory paths and frozen identities.
- See [deployment](reproducible-deployment.md), [development](development.md),
  [control baseline](control-baseline-63f.md) and [provenance](provenance.md).

The maintainer's pre-edit backup at
`../RoboTactile-next-artifacts/opensource-preparation-20261115/source-before.tar.gz`
is local and unavailable for download. Track source, external weights, runtime
archives and result artifacts separately. Source preparation leaves remote
workers, ledgers and runtime settings intact.

## Historical candidate and formal release requirements

The November candidate has no recorded test, build or CI pass here. Record CPU, Torch,
distribution, native model, Isaac, encoder capture, closed-loop and formal
cohort checks separately. Known limitations include historical depth display
buffer aliasing. Complete reproduction also needs environment versions, weights,
task assets, references, calibration and shareable inputs. Confirm the security
contact, release version and publication scope before distribution. Preserve
third-party notices and obtain separate rights for external components and weights.

The following commands describe future authorized operations.

## Source snapshot

Export a local snapshot using the standard-library script.

```sh
python3 scripts/export_source.py --output /absolute/outside/repo/robotouch-source.tar.gz
```

The exporter includes allowlisted source paths and a per-file SHA256 manifest.
It omits environments, state, weights, caches, AGENTS and private intermediates.
Record the actual output path separately. Export performs no builds, tests,
deployment or publication. During historical preparation, maintainers moved
14 intermediates from `temp/` and `.playwright-cli/` to external storage and
excluded both paths from distribution. Historical experiment artifacts remain separate.

## Distribution contents

The wheel contains `robotouch`, two import aliases, metadata and licenses. The `pyproject.toml`
sdist allowlist covers code, tests, examples, documentation and notices. Keep
`.editorconfig` and `.gitattributes` with source distributions. Leave frozen
source archives unchanged.

Adapters require separate upstream checkouts. Exclude weights, Isaac, cuRobo,
datasets, private deployment settings, historical runs, environments, caches
and large raw artifacts. Small measured CSVs under `examples/reproduction/results/`
document their sources and snapshot scope. They omit paper-specific Clean
conversions and cannot replace raw input and output evidence.

The build configuration also excludes tokens, SSH keys, model weights, NumPy
data and SQLite state. `.gitignore` helps prevent accidental commits. Inspect
actual package members with `scripts/check_release.py` after building.
Use `pyproject.toml` for dependencies and extras. Install external models and
runtimes under their own terms, separately from the Torch test environment.

Review attribution and unresolved source questions against the actual files,
[provenance.md](provenance.md) and [THIRD_PARTY_NOTICES.md](../THIRD_PARTY_NOTICES.md).
These records grant no additional rights.

## Local build and validation

When authorized, run from the repository root in an isolated environment.
Choose a fresh external output directory for each candidate and retain logs
and failure evidence. Stage dependencies in advance for offline builds.

```bash
python -m pip install -e '.[dev,preview]'
python -m ruff check src tests examples scripts
python -m pytest -q tests --junitxml=../RoboTactile-next-artifacts/release-candidate/tests.xml
python scripts/check_test_results.py ../RoboTactile-next-artifacts/release-candidate/tests.xml --allow-missing-torch
python -m robotouch.cli --help
python examples/deployment/prepare_noise_batch.py --help
python -m hatchling build -t wheel -t sdist -d ../RoboTactile-next-artifacts/release-candidate/dist
python scripts/check_release.py ../RoboTactile-next-artifacts/release-candidate/dist
```

Batch preparation requires `--contract` and canonical absolute POSIX paths for
`--remote-outputs`, `--remote-source-root` and `--remote-state-root`. Specify jump
exceptions with repeatable `--proxy-jump-exclude-node`. Consult `--help` for
remaining arguments without starting a model.

Record which checks ran and their results.

- Run CPU tests on Python 3.10 and 3.12 with preview dependencies, Ruff and CLI
  help. Include headless OpenCV reference resizing, sampling analysis and
  normalization regressions. Missing `cv2` cannot justify a skip.
- Run Torch regressions separately with CPU Torch. Record versions and skips.
- Build wheel and sdist. Inspect members, licenses, README, sdist docs and
  original templates. Compare source and template bytes. Exclude environments,
  symlinks, caches, credentials, models and generated outputs.
- Install the wheel in a clean environment. Check metadata, imports and installed
  CLI entry points. Unpack the sdist in a separate temporary directory and rebuild
  the wheel to check completeness.

See `.github/workflows/ci.yml` for commands and the matrix. CI uses read-only
permissions, pinned action commits and checkout without persisted credentials.
It has no publication or deployment job. See [GitHub Python CI](https://docs.github.com/en/actions/tutorials/build-and-test-code/python)
and [Actions security](https://docs.github.com/en/actions/reference/security/secure-use).
`scripts/check_release.py` checks package parity. `scripts/check_test_results.py`
allows only specified Torch skips in CPU jobs and none in Torch jobs.
A CI pass requires successful logs for the exact commit. CPU and packaging checks
do not establish native model loading, Isaac operation, encoder capture,
closed-loop execution or formal results.

## Release handoff

Record Git SHA, working tree state, Python and dependency versions, tests,
skips, build commands and wheel/sdist SHA256 values. Rebuild after final edits.
Describe behavior changes, compatibility and outstanding checks in release notes.

With explicit release authorization, confirm the repository or package index,
update version metadata and locks, validate the final candidate and perform only
the approved commit, tag, push or upload steps. Otherwise provide local sources,
available validation records and limitations. Label unbuilt candidates explicitly.

See [deployment](deployment-entrypoints.md), [monitoring](monitoring.md) and
[control lifecycle](control-lifecycle.md). Source publication does not require
restarting batches or changing frozen queues, manifests or accepted results.
