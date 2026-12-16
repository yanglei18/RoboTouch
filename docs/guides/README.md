# Run RoboTouch locally

## First run

If you finished the [CPU quick start](../../README.md#quick-start), use that
report below. Otherwise, run the following command from the installed checkout.

```sh
robotouch evaluate --model examples/my_policy.py --output robotouch-output/first-run
```

Open `robotouch-output/first-run/report.html`. Look for **synthetic** and
one matched group. The same seed runs once under Clean and once under each
of 14 faults. A seed counts only when all 15 conditions have eligible evidence.
If the count is zero, check `summary.json` for exclusions and `per_seed.csv`
for individual outcomes. [Read the results](results.md).

On a desktop, `--model` opens the report automatically. Use `--no-open` to
save it without launching a browser. SSH and CI sessions already do this.
Use `--quiet` to hide progress and time estimates on stderr.

## Use your own model

For an installed predictor, copy and edit the [one-file adapter](../../examples/real_task/README.md#write-your-entry-point)
as shown in the [project layout](../../README.md#project-layout). Run it from the RoboTouch checkout in the
[simulator environment](../../examples/real_task/README.md#prepare-the-inputs).
This example selects Insert Hole and the first seed across all 15 conditions.
Only load files you trust.

```sh
robotouch evaluate --model examples/real_task/my_model_policy.py --task insert_hole --assets assets/insert_hole --first-group
```

Remove `--first-group` for all seeds. `--task` overrides `TASK`. RoboTouch looks
for the bundle in `--assets`, then `ROBOTOUCH_ASSETS`, then `assets/<task>`.
A missing or mismatched bundle stops the run. For a CPU-only exercise,
edit a copy of [the demo controller](../../examples/my_policy.py) and keep
`TASK = "demo_contact"`. Omit `--first-group`, `--task` and `--assets` for that demo.

## Stop and continue

For checkpointing, use a local POSIX filesystem. On the **first run**, supply
both `--output` and `--run-id`. Set `ROBOTOUCH_RUN_ID` to a stable digest of
your code, environment and external inputs.

```sh
robotouch evaluate --model examples/real_task/my_model_policy.py --output robotouch-output/long-run \
  --run-id "${ROBOTOUCH_RUN_ID:?Set the pinned input digest}"
```

After the interrupted process exits, repeat the command with [`--resume`](resume.md).
RoboTouch keeps saved rows and restarts any unfinished condition.

## Work in Python

To inspect the CPU run without rerunning it, load the saved results.

```python
from robotouch import Results

saved = Results.load("robotouch-output/first-run")
print(saved.summary()["coverage"])
saved.export("robotouch-output/report-copy")  # Use a fresh destination.
```

### Pass your own prediction function

This CPU controller holds position if either fingertip reading is missing.

```python
import numpy as np
from robotouch import Benchmark, Policy, api

step = 0.125


def predict(obs):
    target = obs.proprio.copy()
    left = obs.sensor("left").payload
    right = obs.sensor("right").payload
    if left is not None and right is not None:
        target[0] -= step * np.sign(left.mean() - right.mean())
    return target


identity = api.PolicyIdentity(
    system_id="balance-fingertips",
    checkpoint_sha256=api.canonical_hash("demo-no-weights"),
    config_sha256=api.canonical_hash({"step": step, "absent": "hold"}),
    action_spec="qpos8_next_step",
    consumes_tactile=True,
    supports_structural_absence=True,
)
policy = Policy.from_callable(predict, identity=identity)
results = Benchmark.demo(model=policy).evaluate()
print(results.summary()["coverage"])
print(results.report_path)
```

`Policy.from_callable` shares the function across episodes. For a model with
memory, create a [fresh instance per episode](../extend/policy.md#connect-a-model).
For trained models, record the checkpoint digest and inference settings in
`PolicyIdentity`. See [TorchPolicy](../extend/pytorch.md) for PyTorch.

### Run a prepared task from Python

To supply your own simulator, define `build_benchmark` in `my_project/job.py`.
Replace the adapter imports with your own. Each factory takes an
`api.ResourceScope` and returns a fresh instance per episode. Supply clean
observations so RoboTouch applies faults once, before preprocessing.
For a new task, follow the [custom task guide](../extend/simulator.md).

```python
from robotouch import Benchmark
from my_project.adapters import make_environment, make_policy, TASK_INSTRUCTION

def build_benchmark():
    return Benchmark(
        task="insert_hole",
        model=make_policy,
        env=make_environment,
        instruction=TASK_INSTRUCTION,
        action_spec="qpos8_next_step",
        assets="assets/insert_hole",
    )
```

Keep `protocol.json` and `rest-reference.json` together in the
[task directory](assets.md). Check the binding before running.
This check covers the protocol and rest reference only.

```sh
robotouch check-assets --task insert_hole --assets assets/insert_hole
robotouch evaluate --factory my_project.job:build_benchmark --output ../insert-hole
```

The CLI runs all seeds. In Python, `first_group()` selects the first seed
of a single frozen task.

```python
from my_project.job import build_benchmark

bench = build_benchmark()
results = bench.first_group().evaluate()
print(results.report_path)
print(results.summary()["exclusions"])
```

Use `bench.evaluate()` for all seeds. Each call creates a fresh directory under
`robotouch-output/` by default. If the factory manages simulator lifetime,
evaluate inside `with build_benchmark() as bench:`. For [multiple tasks](../extend/task-suite.md),
return `Benchmark.from_tasks(build_tasks())`.

## Job files

For repeat runs, save the command settings in [JSON](../../examples/jobs/demo.json)
or [YAML](../../examples/real_task/insert_hole.yaml). YAML requires
`python -m pip install -e '.[yaml]'`.

```sh
robotouch evaluate --config examples/jobs/demo.json
robotouch report --input robotouch-output/demo-json
```

Use `mode: demo` for the built-in CPU policy (also available via `--demo`).
For `benchmark` or `custom`, set `factory` to a trusted `module:function`.
The protocol determines seeds and conditions. Relative `output` paths start
at the job file's directory. CLI `--output` overrides them from the working
directory, and `--run-id` overrides `run_id`.
