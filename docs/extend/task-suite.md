# Build a suite of tasks in Python

Use one policy and one simulator to compare all conditions at matching
initial states. RoboTouch selects the default perturbation protocol. You do
not need a version name, a severity flag or a loop over fault IDs.

For a single command or a job file, start with the [local runner](../guides/README.md).
This guide covers the lower-level `BenchmarkTask` and `evaluate_all` APIs.

## Try the complete workflow on CPU

Follow the [installation steps](../../README.md#quick-start). Run either
demo from the repository root. The first uses NumPy only.

```sh
python examples/06_evaluate_all.py --output ../contact-demo
```

For a PyTorch module with the same synthetic task, use [example 05](pytorch.md).

```sh
python -m pip install torch
python examples/05_pytorch_policy.py --all-conditions ../torch-demo
```

Each command creates a new directory. Open `report.html` in a browser.
Read the matched group count first, then look at the fault heatmap and
episode diagnostics. The [export guide](../guides/results.md) explains every
file, the denominators and the meaning of an undefined score.

Both demos use one synthetic seed. Two fingertip images change as the
controller moves a joint. A ten-second sequence at 60 Hz includes contact,
motion and release. Success depends on the final joint position. The
[demo backend](../../src/robotouch/sdk/demo.py) supplies its own rest images and
calibration. Its output carries `mode=synthetic`. It illustrates the
evaluation flow and cannot establish performance on a benchmark task.

## Bind your own model and simulator

For a real task, prepare the following inputs in your own project.

| Input | What the runner needs |
| --- | --- |
| Task protocol | A complete single-task `FrozenProtocol` JSON file with the approved seeds, condition orders, limits and materialized manifests. |
| Rest reference | The matching `RestReferenceBundle` JSON produced by `robotouch.observation_archive.rest_reference_to_dict`, including both raw image payloads. |
| Simulator | A [backend factory](policy.md#connect-a-simulator) that returns clean observations at the task's recorded cadence and implements the task's success criterion. |
| Policy | A [PyTorch factory](pytorch.md) or [another policy adapter](policy.md#connect-a-model) with the correct checkpoint, instruction, preprocessing, and action space. |

Obtain the complete protocol and rest bundle from your prepared task
assets. The archived science excerpts and the gallery's synthetic
references cannot replace these files. See [external assets](../guides/assets.md)
and the [protocol guide](../noise-baseline.md) for the data requirements.
The local runner checks each supplied protocol and rest reference before
opening a simulator. It rejects incompatible inputs without substituting
demo data.

### Define the task module

Create `my_project/robotouch_job.py` in your installed Python project. In
this template `.adapters` is your module. It supplies `make_backend(scope)`
for this task and `make_policy(scope, *, checkpoint)` for your model.
Change the file paths, instruction and action space to match your task.

```python
from functools import partial
from pathlib import Path

from robotouch import BenchmarkTask
from .adapters import make_backend, make_policy


def build_tasks():
    assets = Path(__file__).resolve().parent / "assets" / "insert_hole"
    yield BenchmarkTask.from_files(
        protocol=assets / "protocol.json",
        rest=assets / "rest-reference.json",
        instruction="Insert the peg into the hole.",
        action_spec="qpos8_next_step",
        backend_factory=make_backend,
        policy_factory=partial(make_policy, checkpoint=assets / "policy.pt"),
    )
```

Yield one `BenchmarkTask` per distinct task. Pass a task-specific factory
to each binding if your simulator or checkpoint varies by task. Keep
`PolicyIdentity.system_id` fixed across tasks. Keep the full policy
identity, including checkpoint and configuration hashes, fixed within
each task. An optional `reset_validator(receipt)` can raise on additional
simulator-specific reset mismatches.

Each factory receives an `api.ResourceScope`. Register partially acquired
resources with `scope.own(resource)` and provide a `close()` method.
The engine owns the returned objects. Instantiate a fresh policy session
and backend per episode. Clear recurrent state, pending chunks and history
at reset. Only the engine injects faults. Do not pre-corrupt the images
or pass the condition label to your model.

### Run once

With your project importable in the same environment, run one command.

```sh
python examples/06_evaluate_all.py --tasks my_project.robotouch_job --output ../my-run
```

Use a trusted local module. The command imports it and calls `build_tasks()`.
Omitting `--tasks` explicitly selects the CPU demo. You can also call the
same runner directly from Python instead of using the command.

```python
from my_project.robotouch_job import build_tasks
from robotouch import evaluate_all

summary = evaluate_all(build_tasks(), output_dir="../my-python-run")
print(summary["coverage"])
print(summary["overall"]["mrd_pct"])
```

## What runs and what counts

1. The runner checks the frozen 60 Hz or 120 Hz task profile, manifests,
   rest digest, acceptance settings, 100 seeds and per-seed order. It
   uses the recorded timing and operator seeds without rescaling.
2. For each seed it runs Clean once, then follows the recorded order of
   the 14 faults. A full task schedules 1,500 episodes. Every episode
   resets with the same initial and exogenous seed within its group.
   The policy gets an opaque episode ID. Before inference, the runner
   compares each fault reset's simulator state digest with Clean.
3. A valid Clean task failure still provides a matched starting point.
   If Clean lacks eligible evidence, the remaining conditions for that
   seed are marked as skipped. A delivery failure excludes the group
   from paired metrics. A model or backend execution error, identity
   mismatch or cleanup error stops the run and exports partial records.
4. The runner exports all recorded rows and scores only complete groups.
   Read `coverage` and `exclusions` alongside the scores. Start each run in
   a fresh directory. To continue an interruption, enable [checkpoints](../guides/resume.md)
   with `run_id` from the first call. The runner never retries recorded failures.

`mode=frozen_local` identifies an in-process comparison using the frozen task
inputs. It does not qualify a new model for the benchmark, establish
tensor-level input evidence, write to a ledger or grant formal acceptance.
For managed campaigns use the [deployment workflow](../operations/README.md).
