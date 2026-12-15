# Evaluate a new policy on Insert Hole

This example runs your policy in **UniVTAC** with the frozen **120 Hz**
Insert Hole task. For each of 100 starting states, RoboTouch runs Clean
and all 14 tactile faults. That is **1,500 planned episodes** for one policy.
The output is a local evaluation with mode `frozen_local`.

You supply **one importable policy factory**. The [task binding](insert_hole.py)
owns Isaac Sim, reset, fault delivery, action execution and scoring. Your
model can live in its own repository. No change to the RoboTouch model
registry is required.

[Inputs](#prepare-the-inputs) · [PyTorch](#connect-a-pytorch-checkpoint) · [Other policies](#connect-an-existing-predictor) · [Run](#evaluate) · [Results](#read-your-results)

## Prepare the inputs

Use this binding if your policy commands **absolute joint targets** at
120 Hz. Each target contains seven arm joints and one gripper position.
A policy that runs at 60 Hz or commands end-effector poses needs a
[compatible task binding](../../docs/local-runs.md#use-your-own-model).
Two eight-element vectors can describe different actions.

Use the task's own instruction, success predicate and `rgb_marker`
tactile stream. The binding reads them from the [task registry](../../src/robotouch/integrations/univtac_backend/tasks_v1.json).

| You need | Where it comes from |
| --- | --- |
| Linux GPU environment | Your Isaac Sim, Isaac Lab and cuRobo installation, with the [pinned UniVTAC checkout](https://github.com/destinyls/UniVTAC/tree/05bcd3edb92237107efa40105292a24f1a9fd761), robot and scene assets. |
| Task files | The complete `protocol.json` and matching `rest-reference.json` from the same frozen Insert Hole task bundle. |
| Policy | Your inference code, trained weights, preprocessing and action decoder. |

The repository includes the binding and fault operators. You need to obtain
the [external assets](../../docs/external-assets.md) separately. The fault
templates and archived scores cannot replace the two task files. Without
those files, you can still [learn the interface on CPU](../../docs/pytorch.md)
or [evaluate a custom task](../../docs/custom-task.md).

Use the Python environment that already runs your simulator and model.
The PyTorch adapter requires PyTorch 2.6 or later in the 2.x series. Keep
an existing compatible GPU build. From the repository root, install
RoboTouch and expose the example directory. Replace the paths below.
`POLICY_DIR` will contain your `my_policy.py` and checkpoint. Choose a
fresh writable runtime path separate from the assets and report directory.

```sh
python -m pip install -e .
export POLICY_DIR=/absolute/path/to/my_policy_directory
export ROBOTOUCH_ASSETS=/absolute/path/to/insert_hole
export UNIVTAC_ROOT=/absolute/path/to/UniVTAC
export ROBOTOUCH_RUNTIME=/absolute/path/to/new-runtime-directory
export PYTHONPATH="$POLICY_DIR:$PWD/examples/real_task${PYTHONPATH:+:$PYTHONPATH}"
export ROBOTOUCH_POLICY=my_policy:make_policy

robotouch check-assets --task insert_hole --assets "$ROBOTOUCH_ASSETS"
```

Look for `profile=120hz`, 100 seeds and 15 conditions in the JSON output.
This command checks the task protocol and rest reference only. It does
not load the checkpoint, launch Isaac or check GPU availability. If you
set `CUDA_VISIBLE_DEVICES`, the native launcher expects the full UUID of
the single GPU assigned to this process.

## Connect a PyTorch checkpoint

The [RGB policy adapter](rgb_policy.py) works with a stateless PyTorch model
whose `forward(batch)` accepts **one dictionary**. Match these inputs to
your training pipeline before you launch.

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

### Write your entry point

In `$POLICY_DIR/my_policy.py`, import your architecture and bind its weights.
Here `InsertionNet` stands for the class in your installed training package.
Replace the import, constructor settings, revision and filename with yours.
The example uses a trusted raw PyTorch `state_dict` saved as `policy.pt`.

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

`make_policy` is already a callable. The runner calls it with a resource
scope for each episode. [TorchPolicy](../../docs/pytorch.md) reads the weights
once, hashes the bytes, then strictly loads an independent model for each
episode. Include your model revision and the digests of any external
normalization files in `model_config`. The adapter also records its own
source digest in the configuration hash.

### Match your training interface

If your model differs, copy [rgb_policy.py](rgb_policy.py) into `$POLICY_DIR`
and edit that copy. The search path above puts it first.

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

## Connect an existing predictor

If your project already has a stateless `predict(obs)` function, export a
[Policy](../../docs/policy-adapter.md#inputs-and-actions) from the same
`my_policy.py` instead. It must return a finite NumPy array of absolute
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

## Evaluate

The two factory names serve different purposes. `ROBOTOUCH_POLICY` selects
**your model**. The CLI's `--factory` selects **the task and suite**. Run
this command once in the same shell, with a new output directory.

```sh
robotouch evaluate --factory insert_hole:build_benchmark --output robotouch-output/my-insert-hole
```

For a resumable run, read the [resume guide](../../docs/resume.md) before
the first launch. It requires a stable run ID from the start.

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

## Read your results

Open `robotouch-output/my-insert-hole/report.html` or read the saved
summary without rerunning any episode.

```sh
robotouch report --input robotouch-output/my-insert-hole
```

1. Check `frozen_local`, your model ID and **matched groups**. Full coverage
   is `100/100`. A group needs valid outcomes for all 15 conditions. A
   policy can fail the manipulation and still provide a valid outcome.
2. For missing groups, inspect `summary.json` → `exclusions`. Look up the
   corresponding rows, if present, in `per_seed.csv`. A `not_triggered`
   row means the required activation evidence was absent. An
   `execution_error` calls for inspecting the exception. Both exclude the
   group from the comparison.
3. Compare Clean and fault success rates in `per_task.csv`. Report the
   matched denominator alongside the [metrics](../../docs/result-export.md).
   When comparing models, use the same task and matched seed identities.
   Two reports can each cover 99 seeds and still omit different seeds.
   A local report does not grant formal campaign acceptance.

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
