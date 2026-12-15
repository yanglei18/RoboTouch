# Run insert_hole with a local policy

[insert_hole.py](insert_hole.py) connects the packaged UniVTAC simulator
adapter to your installed policy. It targets the **120 Hz insert_hole** profile
used by ACT. A full local comparison schedules 100 seeds × 15 conditions.
Use a dedicated process on a prepared Linux simulator machine. This example
does not perform formal campaign acceptance.

## Prepare the inputs

Use an existing Isaac Sim / Isaac Lab installation with UniVTAC and the
required [external assets](../../docs/external-assets.md). The registry pins
UniVTAC commit `05bcd3edb92237107efa40105292a24f1a9fd761`. The task prompt,
success predicate, `rgb_marker` tactile payload and `qpos8_next_step` action
specification come from that registry. A 60 Hz protocol or EE controller
requires a different binding.

Set these variables in the same environment where RoboTouch and your policy
are installed. Replace the example values with your own paths and import name.

```sh
export ROBOTOUCH_ASSETS=/absolute/path/to/insert_hole
export UNIVTAC_ROOT=/absolute/path/to/UniVTAC
export ROBOTOUCH_RUNTIME=/absolute/path/to/new-runtime-directory
export ROBOTOUCH_POLICY=your_package.insert_policy:make_policy
```

- The assets directory must contain the complete frozen `protocol.json` and
  matching `rest-reference.json`. The runner verifies the protocol and rest
  digest before creating a task. Keep the protocol and references unchanged.
- Choose a writable runtime directory separate from the assets and report.
  Each episode gets a subdirectory named by its opaque episode ID.
- Use a trusted Python module. Its factory takes one `api.ResourceScope`
  and returns a fresh `api.ClosedLoopPolicy`, such as a
  [TorchPolicy](../../docs/pytorch.md). Bind the real checkpoint, preprocessing,
  normalization and action decoding inside your factory. Keep the policy
  identity stable across episodes. The module and factory must work before
  Isaac starts. Leave simulation startup to the binding.
- If `CUDA_VISIBLE_DEVICES` is set, the native launcher expects a single full
  GPU UUID. Use the device assigned to your process.

## Evaluate

From the repository root, check the two task files without launching Isaac.
This step cannot check your policy, GPU or simulator installation.

```sh
robotouch check-assets --task insert_hole --assets "$ROBOTOUCH_ASSETS"
```

Expose the example module in this shell, then choose **one** launch method.
Both methods run the same full local suite. Use a fresh output directory.

```sh
export PYTHONPATH="examples/real_task${PYTHONPATH:+:$PYTHONPATH}"
robotouch evaluate --factory insert_hole:build_benchmark --output ../run
```

Alternatively, install the `yaml` extra and use the [job file](insert_hole.yaml).
It writes to `robotouch-output/insert-hole` in this checkout.

```sh
robotouch evaluate --config examples/real_task/insert_hole.yaml
```

In Python, keep the benchmark inside its context so the application closes
after the suite, including on a Python exception.

```python
from pathlib import Path
from insert_hole import build_benchmark

with build_benchmark() as bench:
    results = bench.evaluate(output_dir=Path("../another-run"))
print(results.summary())
print(results.report_path)
```

## What the binding owns

The first reset launches one headless application with the packaged launcher
settings. Each reset creates a fresh task lease with the episode's actual
initial seed. The native backend checks the construction seed, resets once,
and supplies clean observations. Only the runner applies faults. Give the
policy the delivered observations without adding another fault transform.

The engine closes each backend and releases its task lease before the next
episode. The host reconstructs the stage between leases. This requires a
runtime that supports repeated stage reconstruction. The example does not
restart Isaac after a launch failure or recover a crashed or hung process.

Inspect per-condition status and coverage before interpreting scores. The
runner compares each reset digest with Clean for the same seed. An unmatched
reset or failed task reconstruction leaves incomplete evidence. Never treat
either as a policy failure or substitute synthetic frames.
