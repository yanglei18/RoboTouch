# Run RoboTouch locally

Choose a workflow by the inputs you already have. All paths use the same
episode runner and export format. Local runs leave campaign ledgers untouched.

| Your inputs | Start here | Report mode |
| --- | --- | --- |
| A single Python file | [`robotouch evaluate --model my_policy.py`](../examples/real_task/README.md) | `frozen_local` for UniVTAC, `synthetic` for `demo_contact` |
| A CPU and the repository | `robotouch evaluate --demo --output robotouch-output/contact` | `synthetic` |
| A new simulator or task | [Custom task and NumPy policy](custom-task.md) | `custom` |
| Frozen task files, simulator and policy | [UniVTAC insert_hole binding](../examples/real_task/README.md) | `frozen_local` |

## First run

Follow the [installation steps](../README.md#quick-start) from a source checkout.
The following job uses the synthetic simulator, one seed and all 15 conditions.

```sh
robotouch evaluate --config examples/jobs/demo.json
robotouch report --input robotouch-output/demo-json
```

Open `robotouch-output/demo-json/report.html` offline. Check the mode and
matched group count first. Scores include only seeds with eligible evidence
for **every** condition. Read `summary.json` for exclusion reasons and
`per_seed.csv` for individual outcomes. See [result definitions](result-export.md).

The CLI prints completed conditions and an estimate of the remaining time
to standard error. Use `--quiet` to hide progress. Conditions vary in length,
so the first few estimates can change considerably.

## Use your own model

Use [one Python file](../examples/real_task/README.md) with either a
`MyPolicy` class or the existing `make_policy(scope)` function. Only run
trusted files and imports. Set `TASK` in the file or choose a task on the
command line. Here is the command for a prepared Lift Can task.

```sh
robotouch evaluate --model my_policy.py --task lift_can --assets assets/lift_can
```

The task flag overrides `TASK`. The asset folder comes from `--assets`,
then `ROBOTOUCH_ASSETS`, then `assets/<task>`. A missing task or mismatched
bundle stops the run. The CPU task `demo_contact` uses its own synthetic
inputs. Use `--output` to name a new directory. On a desktop, `--model`
opens the finished `report.html` in your default browser. With `--no-open`,
over SSH or in CI, the command still saves the page and prints its local
link. For checkpointing, supply both `--output` and
[`--run-id`](resume.md) on the first call.

**Bringing your own task binding?** The CLI needs a factory that builds
the complete benchmark. In an importable module such as `my_project/job.py`,
define a zero-argument function. Substitute your policy factory, simulator
factory and task instruction for the imports below. See the
[simulator binding](../src/robotouch/sdk/_univtac.py) for a working pattern.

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

Each episode factory takes an `api.ResourceScope` and returns a fresh policy
or backend. Use [Policy and Environment](custom-task.md) for array predictors
and single-step simulators or [TorchPolicy](pytorch.md) for PyTorch checkpoints.
The simulator provides clean observations. RoboTouch applies faults once,
before policy preprocessing. Keep the same action convention on both sides.

Each task needs `protocol.json` and `rest-reference.json` in the same directory.
Omit `assets` to use `assets/<task>` from the current working directory.
For the [included 120 Hz tasks](external-assets.md), prepare the files once
with `python scripts/prepare_assets.py --all` from the checkout. Checking
these files verifies the protocol, task and rest binding. It does not load
weights or check simulator availability.

```sh
robotouch check-assets --task insert_hole --assets assets/insert_hole
robotouch evaluate --factory my_project.job:build_benchmark --output ../insert-hole
```

The factory can also return a context manager yielding a `Benchmark` to
manage a simulator application across episodes. In an existing project with
multiple [BenchmarkTask bindings](evaluate-all.md), return
`Benchmark.from_tasks(build_tasks())`. The runner takes the condition order,
seeds, clocks and limits from each task's protocol.

## Job files

JSON works with the base installation. To use YAML, install the extra.

```sh
python -m pip install -e '.[yaml]'
robotouch evaluate --config examples/jobs/demo.yaml
```

| Key | Meaning |
| --- | --- |
| `mode` | Required. Use `demo`, `benchmark` for frozen task files, or `custom` for an exploratory task. |
| `factory` | Required for `benchmark` and `custom`. Give a trusted importable `module:function`. Omit it for `demo`. |
| `output` | Fresh directory relative to the job file, or an absolute path. CLI `--output` overrides this relative to the working directory. |
| `run_id` | Optional stable identifier of your pinned external inputs. CLI `--run-id` overrides it. |

Only load trusted jobs. A factory imports and runs Python code. A job file
cannot override the protocol or change a custom run into a benchmark run.
The [insert_hole YAML file](../examples/real_task/insert_hole.yaml) shows
how to select a real binding after installing its dependencies.

## Stop and continue

For long evaluations, pass a stable digest of all external inputs on the
**first** invocation. Here `ROBOTOUCH_RUN_ID` is a value you set from your
own pinned assets, code and environment. Use a local POSIX filesystem.

```sh
robotouch evaluate --factory my_project.job:build_benchmark \
  --output ../long-run --run-id "${ROBOTOUCH_RUN_ID:?Set the pinned input digest}"
```

After an interruption, ensure the first process has exited. Repeat the
same command with `--resume`. Stored conditions stay recorded. An interrupted
condition without a saved row starts again. The [resume guide](resume.md)
explains locking, identity checks and when a fresh directory is required.

## Work in Python

```python
import robotouch as rt

bench = rt.Benchmark.demo()
print(bench.mode, bench.episodes, bench.task_profiles)

def progress(event):
    print(event["completed"], event["total"], event["condition"], event["status"])

results = bench.evaluate(progress=progress)
print(results.report_path)
saved = rt.Results.load(results.directory)
print(saved.summary()["coverage"])
saved.export("robotouch-output/report-copy")
```

Without an explicit path, each `evaluate()` call creates a fresh directory
under `robotouch-output/`. Checkpointing requires an explicit path. Use a new
destination for each export. Reading and copying the reports starts no episodes.

### Pass your own prediction function

For a stateless policy you can pass a callable directly. This complete
CPU example uses the same synthetic contact task as the quick start. Its
controller moves toward the dimmer finger and holds position when a sample
is absent. Run it in the Python environment where you installed RoboTouch.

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

`Policy.from_callable` shares one function across episodes. The demo has
no checkpoint, so its identity records that fact. For trained models, bind
the actual file digest and inference settings. If the model retains history,
use a [fresh instance per episode](../README.md#evaluate-your-model) or
[implement the lifecycle callbacks](policy-adapter.md#connect-a-model).

### Run a prepared task from Python

If you already implemented [`build_benchmark()`](#use-your-own-model)
above, import it from your own project. For a single frozen task, select
the first seed before calling `evaluate()`.

```python
from my_project.job import build_benchmark

bench = build_benchmark()
results = bench.first_group().evaluate()
print(results.report_path)
print(results.summary()["exclusions"])
```

Use `bench.evaluate()` for a fresh run with all seeds. If your factory
returns a context manager, run the evaluation inside
`with build_benchmark() as bench:` so the simulator closes afterward.
