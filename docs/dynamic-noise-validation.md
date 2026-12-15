# Historical v1 local validation

The 2026-10-11 record covers [v1](dynamic-noise.md) and predates [v3](dynamic-noise-v3.md). The figures and hashes below are archival. No checks were rerun for this documentation update.

The original work covered schema v3 compilation, rejection of the retired candidate, static compatibility, rest-bound F5 motion reversal, immutable diagnostics, archive provenance, independent delivery checks, explicit N0 forward binding and offline input replay.

| Historical check | Recorded outcome |
|---|---|
| Source and non-editable wheel suites | Each reported 205 passed, 0 skipped, 0 failed. The wheel ran outside the repository with `env -u PYTHONPATH`. |
| Ruff and formatting | Lint passed for src/robotactile and tests. Format checks passed for 27 changed Python files. |
| Packaging and syntax | 169 Python files matched source bytes in wheel and sdist and parsed with Python 3.10 syntax. No Python 3.10 runtime test. |
| CPU PyTorch toy encoder | Passed original tensor identity, clone rejection, prefix, budget, missing event and call-count checks. |
| Headless Chrome | Synthetic F3 fixture loaded six images for each of four samples. Buttons and slider passed with zero page errors. |

The checks establish no real N0 checkpoint binding, CUDA performance, Isaac rollout, hardware calibration, deployment or task success.

## Historical environment and artifacts

Python 3.12, NumPy 2.2.6, pytest 9.1.1, torch 2.14.1, Pillow 12.3.0, ijson 3.5.1 and Playwright 1.63.0 ran in an isolated environment. The temporary directory `/tmp/robotactile-formal-noise-tests.AfjsD0` may have expired. Preview files were `preview/index.html`, `preview.png` and `verify_preview.py`.

```sh
PYTHONPATH=src /tmp/robotactile-formal-noise-tests.AfjsD0/venv/bin/python -m pytest -q tests
```

| Artifact | SHA256 |
|---|---|
| source-tests.xml | `39ecd0001fa7934eb367d55f7c6e354e4234b8cbcc1a1994fce12bb219b0c53d` |
| wheel-tests.xml | `cb62e93a6a0d6b98f935d1d0e28472dd738f98f8eb7fc5d150ccf81df646c4e5` |
| dist/robotactile_next-0.1.0a3-py3-none-any.whl | `8666544705c9516c55bfb7efaf0f08501af89fe6872e47d5604d4394819e9dec` |
| dist/robotactile_next-0.1.0a3.tar.gz | `326a1cde6ada49dd26f61fdc8dbec4ae1083babb76ffa4bbd9e6eeffb8174d96` |
