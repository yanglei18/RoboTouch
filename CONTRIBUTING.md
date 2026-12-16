# Contributing to RoboTouch

Start with the [method and operator guide](docs/benchmark.md),
[code map](docs/extend/README.md) and [extension examples](docs/extend/engine.md).
Write code, examples, comments and documentation in English. Keep upstream
identifiers and recorded metadata intact. Credit upstream sources and retain
applicable notices when reusing code.

## Choose the right boundary

- **Policy or simulator** — implement the [public interfaces](src/robotouch/api.py).
  Keep preprocessing, action execution and checkpoint identity in the adapter.
  Keep fault state in the shared kernel so every policy receives the same
  intervention contract.
- **Fault** — give a new mechanism its own identity, state lifetime, clock and
  observable effect. Document its rest, calibration and missing-input rules.
  Preserve existing manifests, registry keys and factory paths.
- **Metric** — expose the numerator, denominator and task set. Follow the
  [snapshot conventions](docs/archive/metrics.md) for accepted groups, missing
  coverage, ties and zero Clean. Label derived or synthetic data clearly.
- **Infrastructure** — use the existing deployment and batch service interfaces.
  Keep monitoring read-only and follow the [lifecycle rules](docs/operations/controller.md).
  Record scheduling changes separately from the scientific protocol.

Place reusable modules under `src/robotouch` and portable examples under
`examples`. Preserve historical readers. A change to checkpoints, dose, timing,
calibration, seeds, acceptance or outcome selection needs a separately
identified protocol. See the [frozen baseline](docs/noise-baseline.md).
Never overwrite historical results, failed attempts or previously accepted groups.

## Prepare a contribution

Use a focused branch and Conventional Commits. Explain the problem, observable
behavior and compatibility impact. Include a focused regression case for
changed behavior when appropriate. Keep the diff local to the change and
follow `.editorconfig` and `.gitattributes`.

These are the development commands for an isolated Python 3.10+ environment.

```sh
python -m pip install -e '.[dev,preview]'
python -m ruff check src tests examples scripts
python -m pytest -q tests
python -m robotouch.cli --help
python examples/deployment/prepare_noise_batch.py --help
```

The preview extra installs headless OpenCV for resizing and normalization.
Torch-dependent paths require a compatible environment. In the pull request,
list what ran, what was skipped and what remains unverified. Distinguish
offline results, input captures, closed-loop runs and formal acceptance.
See [release preparation](docs/operations/release.md) for distribution checks.

Keep credentials, private configurations, external weights, logs, video and
run artifacts outside the repository. Code review and deployment are separate
decisions. Report sensitive issues through the [security process](SECURITY.md).
