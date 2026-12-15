# Evaluate your model on Insert Hole

Your model decides **how to move**. RoboTouch runs the robot in simulation,
changes what the fingertips feel and reports how often the robot succeeds.

**[1. Set up](#prepare-the-inputs) → [2. Add your model](#connect-a-pytorch-checkpoint) → [3. Run](#evaluate) → [4. Read the report](#read-your-results)**

## Prepare the inputs

This example runs at **120 Hz**. Each action sets the positions of seven arm
joints and one gripper. If your model commands an end-effector pose or uses
another control rate, follow the [custom task guide](../../docs/local-runs.md#use-your-own-model).

You need three things before you start.

- **A working simulator.** Use Linux with a GPU, Isaac Sim, Isaac Lab,
  cuRobo and [UniVTAC](https://github.com/destinyls/UniVTAC/tree/05bcd3edb92237107efa40105292a24f1a9fd761)
  with its robot and scene assets.
- **Two task files.** Put `protocol.json` and `rest-reference.json` from the
  same 120 Hz Insert Hole bundle in one folder. These
  [external files](../../docs/external-assets.md) are not in the repository.
- **Your trained model.** The example below uses PyTorch 2.x (2.6 or later) and a
  `state_dict` saved as `policy.pt`. Already have a `predict(obs)` function?
  Use [this shorter option](#connect-an-existing-predictor) in step 2.

If you just want to see a report, try the [CPU demo](../../README.md#quick-start).
It includes a small task and a controller.

From the RoboTouch repository root, use the environment that runs your
simulator and model. Replace the four paths below. Pick a new runtime folder
for the simulator to write to.

```sh
python -m pip install -e .
export POLICY_DIR=/path/to/your/model
export ROBOTOUCH_ASSETS=/path/to/insert_hole
export UNIVTAC_ROOT=/path/to/UniVTAC
export ROBOTOUCH_RUNTIME=/path/to/new-runtime-folder

robotouch check-assets --task insert_hole --assets "$ROBOTOUCH_ASSETS"
```

Look for **120hz, 100 seeds and 15 conditions**. This checks the two task
files only. If you set `CUDA_VISIBLE_DEVICES`, use one GPU's full UUID.

## Connect a PyTorch checkpoint

### Write your entry point

Create **one file**, `my_policy.py`, next to your weights.

```text
your/model/
├── my_policy.py    ← create this
└── policy.pt       ← your trained weights
```

Paste the following into `my_policy.py`. Replace the example import and
`InsertionNet` with your own model class. Fill in your training settings,
weights filename, model ID and code revision. Keep the name `make_policy`.

```python
from pathlib import Path

from my_training.network import InsertionNet
from rgb_policy import bind_checkpoint

architecture = {"width": 256}

make_policy = bind_checkpoint(
    lambda: InsertionNet(**architecture),
    checkpoint=Path(__file__).with_name("policy.pt"),
    model_id="insertion-net",
    model_config={"architecture": architecture, "revision": "training-commit-here"},
    device="cuda:0",
)
```

### Check what goes in and out

The [example adapter](rgb_policy.py) calls `model(batch)`. Check these two conventions.

- **Input** is a dictionary with `head`, `wrist`, `touch` and `qpos`.
  Images use RGB values from 0 to 1. The adapter fills missing fingertip
  images with black. Keep this only if it matches your training setup.
- **Output** is one set of eight absolute joint targets, or a sequence
  of targets. Return a tensor or a dictionary with an `actions` tensor.

If your model expects something different, copy `rgb_policy.py` next to
`my_policy.py` and adjust `preprocess` for inputs and `decode` for outputs.
RoboTouch already applies each fault once. Feed the model the images it
receives, even when they are distorted or missing.

<details>
<summary>Tensor shapes, missing touch and models with memory</summary>

| Delivered observation | Model input | Shape and meaning |
| --- | --- | --- |
| `obs.vision["top"]` | `batch["head"]` | `[1, 3, 270, 480]` head RGB |
| `obs.vision["wrist_l"]` | `batch["wrist"]` | `[1, 3, 270, 480]` wrist RGB |
| `obs.sensor("left").payload` and `obs.sensor("right").payload` | `batch["touch"]` | `[1, 2, 3, 240, 320]` tactile RGB, left then right |
| `obs.proprio` | `batch["qpos"]` | `[1, 8]` measured positions in simulator units |

The adapter converts RGB to float32 in [0, 1]. It expects a floating tensor
or a dictionary with an `actions` tensor. Use `[1, 8]` for one absolute
target or `[1, H, 8]` for a sequence of H targets. RoboTouch executes that
sequence in order until the task ends or a limit is reached. Return only
the part your policy intends to execute before the next observation query.

### Match your training interface

The run command loads your local copy of `rgb_policy.py` first.

- **Inputs.** Edit `preprocess` to match your camera selection, resolution,
  channel order and normalization. Use only the delivered observations.
  The runner has already applied the fault.
- **Missing touch.** Under A1 and A2, `payload` can be `None`. This example
  supplies black RGB to the model and leaves the evaluation record intact.
  Use this convention only if it matches your policy. For a native mask,
  pass the actual presence bits. If your model cannot handle absence,
  declare `supports_structural_absence=False` and reject that input
  explicitly. Substituting a clean frame would invalidate the comparison.
- **Actions.** Edit `decode` to extract and denormalize outputs. The binding
  expects `qpos8_next_step`. For deltas, use your policy's own conversion
  to absolute targets. If decoding needs the current state, return it with
  the predictions from a model wrapper.
- **Memory or language.** For recurrent state, action buffers or a task
  instruction, use [episode hooks](../../docs/pytorch.md#weights-and-episode-state).
  Read `context.instruction` on reset and update history from the actions
  actually executed. The checkpoint helper shares its stateless transforms.

The adapter reads a trusted checkpoint once and loads a fresh model for
each episode. The run records a hash of the weights and the adapter.
Include the digests of any external normalization files in `model_config`.

</details>

## Evaluate

Run this in the same shell. `my_policy:make_policy` means “use `make_policy`
from `my_policy.py`”. Keep `insert_hole:build_benchmark` unchanged.

```sh
export PYTHONPATH="$POLICY_DIR:$PWD/examples/real_task${PYTHONPATH:+:$PYTHONPATH}"
export ROBOTOUCH_POLICY=my_policy:make_policy

robotouch evaluate --factory insert_hole:build_benchmark \
  --output robotouch-output/my-insert-hole
```

This schedules **1,500 episodes**. Each of 100 starting states gets one
Clean run and 14 runs with faulty touch. Use a fresh output directory.
If you need to pause and resume, [set a run ID](../../docs/resume.md)
before you start.

## Read your results

Open **`robotouch-output/my-insert-hole/report.html`**.

1. **How many starting states have complete results?** Look at **Matched**.
   A value of
   `100/100` means every starting state has all 15 valid outcomes. A failed
   insertion counts as an outcome. A missing run leaves a gap.
2. **Which fault hurts most?** Compare each fault's success rate with
   Clean. For example, a fall from 80% to 60% is a drop of 20 percentage
   points. Use the same starting states when comparing two models.

<details>
<summary>Missing runs, CSV files and reading a saved report</summary>

- `summary.json` lists excluded starting states under `exclusions`.
- `per_seed.csv` shows individual runs. A `not_triggered` row lacks evidence
  that the fault took effect. For `execution_error`, check the exception.
- `per_task.csv` contains success rates by condition. See the
  [metric definitions](../../docs/result-export.md) for details.

This report is a local comparison (`frozen_local`). Formal campaign
acceptance is separate. Use this command to read the saved summary.

```sh
robotouch report --input robotouch-output/my-insert-hole
```

</details>

## Connect an existing predictor

If you already have a stateless `predict(obs)` function, put the code below
in `my_policy.py` in place of the PyTorch example. Import your own
[predictor](../../docs/policy-adapter.md#inputs-and-actions) and its identity.
The predictor must return a finite NumPy array of absolute
targets with shape `[8]` or `[H, 8]`.

```python
from my_training.inference import identity, predict
from robotouch import Policy

make_policy = Policy.from_callable(predict, identity=identity)
```

Here `identity` is an [api.PolicyIdentity](../../docs/policy-adapter.md#bind-a-checkpoint-or-recurrent-policy)
with the model ID, checkpoint and settings digests, action specification
and tactile capabilities. If you already implement the episode interface,
set `ROBOTOUCH_POLICY=your_package.module:make_policy` directly. This function
must accept one `api.ResourceScope` and return a fresh `api.ClosedLoopPolicy`.
Use trusted modules that can be imported before Isaac starts.

[Continue to the evaluation command →](#evaluate)

## More options

<details>
<summary>Alternative launch methods for the same suite</summary>

The [YAML job](insert_hole.yaml) needs the `yaml` extra. It writes to
`robotouch-output/insert-hole`.

```sh
robotouch evaluate --config examples/real_task/insert_hole.yaml
```

In Python, keep the benchmark inside its context so the application closes
on exit, including on a Python exception.

```python
from insert_hole import build_benchmark

with build_benchmark() as bench:
    results = bench.evaluate(output_dir="robotouch-output/my-insert-hole")
print(results.summary())
print(results.report_path)
```

</details>

<details>
<summary>How the simulator starts and resets between episodes</summary>

The [task binding](insert_hole.py) uses the instruction, success predicate
and `rgb_marker` tactile input from the [task registry](../../src/robotouch/integrations/univtac_backend/tasks_v1.json).

The first reset launches one headless application with the packaged launcher
settings. Each reset creates a fresh task lease with the episode's actual
initial seed. The native backend checks the construction seed, resets once,
and supplies clean observations. Only the runner applies faults. Give the
policy the delivered observations without adding another fault transform.

The engine closes each backend and releases its task lease before the next
episode. The host reconstructs the stage between leases. This requires a
runtime that supports repeated stage reconstruction. The example does not
restart Isaac after a launch failure or recover a crashed or hung process.

</details>
