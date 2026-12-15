# Evaluate your model on UniVTAC

**One file → one command → one report.** Your model chooses the next
action. RoboTouch runs the simulator, applies each tactile fault and
records whether the robot succeeds.

[Set up](#prepare-the-inputs) · [Add a model](#write-your-entry-point) · [Run](#evaluate) · [Read the report](#read-your-results)

**No simulator yet?** After [installation](../../README.md#quick-start),
run `robotouch evaluate --model examples/my_policy.py`. The
[CPU example](../my_policy.py) uses a synthetic contact task with one
seed and no cameras. It demonstrates the interface only.

## Prepare the inputs

You need a Linux GPU machine with Isaac Sim, Isaac Lab, cuRobo and the
[pinned UniVTAC checkout](https://github.com/destinyls/UniVTAC/tree/05bcd3edb92237107efa40105292a24f1a9fd761)
with its robot and scene assets. From the RoboTouch repository root, use
the Python environment where your policy and simulator already work.
If you have a standalone Isaac Sim installation, the alternative below
keeps RoboTouch in a separate virtual environment.

```sh
python -m pip install -e .
export UNIVTAC_ROOT=/path/to/UniVTAC
```

<details>
<summary>Standalone Isaac Sim 4.5 on Linux · install RoboTouch in a fresh venv</summary>

Start in a fresh Bash shell at the root of a new clone. This example uses
Isaac Sim's Python 3.10 and its bundled NumPy and PyTorch. It assumes
Isaac Lab, cuRobo, UniVTAC and TacEx are already set up on the machine.

```bash
export ISAAC_PATH=/path/to/isaac-sim-4.5.0
export ISAACLAB_ROOT=/path/to/IsaacLab
export CUROBO_ROOT=/path/to/curobo
export UNIVTAC_ROOT=/path/to/UniVTAC

unset PYTHONPATH PYTHONHOME PYTHONEXE
export PYTHONNOUSERSITE=1 PYTHONDONTWRITEBYTECODE=1
"$ISAAC_PATH/kit/python/bin/python3" -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade pip==25.3

export ISAACSIM_PATH="$ISAAC_PATH"
export CARB_APP_PATH="$ISAAC_PATH/kit" EXP_PATH="$ISAAC_PATH/apps"
source "$ISAAC_PATH/setup_python_env.sh"
export PYTHONPATH="$VIRTUAL_ENV/lib/python3.10/site-packages:$CUROBO_ROOT/src:${PYTHONPATH#:}"
for pkg in "$ISAACLAB_ROOT"/source/isaaclab* "$UNIVTAC_ROOT"/third_party/TacEx/source/tacex*; do
    if [[ -d "$pkg" ]]; then export PYTHONPATH="$PYTHONPATH:$pkg"; fi
done
python -m pip install -e .
```

Use the same shell to run [the ACT example](#check-one-seed-with-the-released-act-model).
On a shared server, use the UUID of your assigned GPU from `nvidia-smi -L`.

```bash
export CUDA_VISIBLE_DEVICES=GPU-REPLACE-WITH-YOUR-FULL-UUID
export ROBOTOUCH_ASSETS=/path/to/assets/insert_hole
export RESOURCE_NAME=IsaacSim LD_PRELOAD="$ISAAC_PATH/kit/libcarb.so"
```

The task directory must contain both files listed below. You can keep
it and the ACT weights outside the checkout.

</details>

Place the **two matching 120 Hz task files** under `assets/<task>/`.
These [external assets](../../docs/external-assets.md) and your weights
are separate from the repository. For example, a working directory for
Insert Hole looks like this.

```text
my_policy.py                 ← the file you write
policy.pt                    ← your weights
assets/insert_hole/
    protocol.json
    rest-reference.json
```

If your bundle lives elsewhere, supply `--assets /path/to/insert_hole`.
Use a policy trained to output **absolute joint targets** at 120 Hz.
For other rates or end-effector actions, use a
[compatible task binding](../../docs/local-runs.md#use-your-own-model).

## Connect an existing predictor

### Write your entry point

Create `my_policy.py`. Replace `my_training` and the call to `predict`
with your own inference code. If you have a raw PyTorch checkpoint,
you can instead use the [PyTorch template](#connect-a-pytorch-checkpoint).

```python
from pathlib import Path
from my_training import load_model

TASK = "insert_hole"
CHECKPOINT = Path(__file__).with_name("policy.pt")
SUPPORTS_MISSING_TOUCH = True  # This model accepts None for a missing finger.


class MyPolicy:
    def __init__(self):
        self.model = load_model(CHECKPOINT)

    def predict(self, obs):
        return self.model.predict(
            head=obs.vision["top"],
            wrist=obs.vision["wrist_l"],
            left=obs.sensor("left").payload,
            right=obs.sensor("right").payload,
            qpos=obs.proprio,
        )
```

Return a floating NumPy array of shape **`[8]`** for one action or
**`[H, 8]`** for H consecutive actions. Each row gives seven arm positions
and one gripper position in simulator units. Reuse the transforms from
training. Under A1 and A2 a fingertip can be `None`. Use your model's own
missing-input handling and declare support accurately. Never fill in a
clean image or apply a second fault.

## Evaluate

Run the following command in the same shell. Only use model files and
imports you trust. Python executes them locally.

```sh
robotouch evaluate --model my_policy.py
```

This schedules **100 starting states × 15 conditions** for one task.
RoboTouch reads the order and seeds from the frozen protocol. Each group
starts with Clean, followed by the 14 faults. You do not need to select a
protocol version.

### Check one seed with the released ACT model

If you already have UniVTAC ACT installed, point `ROBOTOUCH_ACT_CONFIG` at
its Insert Hole integration file. Its manifest must reference the matching
`policy_last.ckpt`, dataset statistics, encoder and UniVTAC checkout.

```sh
export ROBOTOUCH_ACT_CONFIG=/path/to/act/configs/insert_hole/univtac/integration_config.json
robotouch evaluate --model examples/real_task/act_insert_hole.py --first-group
```

The [single-file adapter](act_insert_hole.py) uses the released ACT loader
and fills missing fingertip images with zeros at the native resolution.
`--first-group` runs Clean and all 14 faults for the first seed in the
validated task file. It works with your own real-task model file too.
Open the printed `report.html` link to inspect this one starting state.
Omit the flag for the full task.

<details>
<summary>Choose another task or a different folder</summary>

Set `TASK` in the file or override it with `--task`. Only select a task
your model supports. For Lift Can, supply its own trained policy and task
files.

```sh
robotouch evaluate --model my_policy.py --task lift_can --assets assets/lift_can
```

The [task registry](../../src/robotouch/integrations/univtac_backend/tasks_v1.json)
contains `grasp_classify`, `insert_HDMI`, `insert_hole`, `insert_tube`,
`lift_bottle`, `lift_can`, `pull_out_key` and `put_bottle_in_shelf`.
Names are case sensitive. Each command selects one task.

- The task folder comes from `--assets`, then `ROBOTOUCH_ASSETS`, then
  `assets/<task>`. Both bundle files must belong to the selected task.
- Use `--output PATH` for a specific new results folder. Otherwise each
  run gets its own folder under `robotouch-output/`. For [resume](../../docs/resume.md)
  set both `--output` and `--run-id` on the first call.
- Each native launch gets a fresh runtime folder inside `ROBOTOUCH_RUNTIME`
  or `robotouch-output/.runtime/`. Keep it separate from the report.
  If you set `CUDA_VISIBLE_DEVICES`, provide the full UUID of one GPU.

</details>

## Read your results

On a desktop, **`report.html`** opens automatically. The page works offline.
Use `--no-open` to skip the browser. Over SSH, copy the printed results
folder to your computer and open `report.html` there.

1. **Matched** tells you how many starting states have all 15 valid
   outcomes. A failed insertion counts as an outcome. A missing run
   leaves a gap.
2. **Clean success** and **Faulty success** show how often the policy
   succeeds with normal and disrupted touch. Find the largest relative
   loss under **Worst fault**.
3. For incomplete groups, look at **Episode diagnostics** and the
   exclusions in `summary.json`. Compare models on the same matched
   seeds. See [how the scores are computed](../../docs/result-export.md).

For a native paired run, check `per_seed.csv`. Within each seed, Clean
records one `canonical_reset` and the 14 faults use `snapshot_replay`.
Look for `reset_exact=True` and a shared `snapshot_sha256` across all 15
rows. Separate simulator launches can produce different starting states
even with the same seed. Compare `reset_sha256` and `snapshot_sha256`
before comparing individual trajectories across runs.

This is a local report (`frozen_local`). Formal campaign acceptance is separate.

## Connect a PyTorch checkpoint

For a stateless `torch.nn.Module` with a raw `state_dict`, start with the
[RGB adapter](rgb_policy.py). Copy it **once** instead of writing the class
above. Run this command only when creating a new file.

```sh
cp -n examples/real_task/rgb_policy.py my_policy.py
```

Append this block to that copy. Replace the example network class, model
ID and training settings with your own. Use a compatible PyTorch 2.x build
(2.6 or later).

```python
from my_training.network import InsertionNet

TASK = "insert_hole"
architecture = {"width": 256}

make_policy = bind_checkpoint(
    lambda: InsertionNet(**architecture),
    checkpoint=Path(__file__).with_name("policy.pt"),
    model_id="insertion-net",
    model_config={"architecture": architecture, "revision": "training-commit-here"},
    device="cuda:0",
)
```

The adapter calls `model(batch)`. Match `preprocess` and `decode` to your
training pipeline. The template uses a black frame for missing touch.
Keep that behavior only if your model was trained for it. Then run
[the same evaluation command](#evaluate).

<details>
<summary>Tensor shapes and action decoding</summary>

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

Adjust normalization, camera selection and any inverse action transform
in your copy. The adapter reads the weights once and creates an independent
model for each episode. Include any external normalization file digests in
`model_config`.

</details>

## More options

<details>
<summary>Episode memory, model identity and advanced adapters</summary>

RoboTouch constructs `MyPolicy()` for each episode. Optional methods
`reset(context)`, `commit(execution)`, `abort(reason_code)` and `close()`
let you read `context.instruction`, track executed actions and release
resources. A terminal step can truncate an action sequence.
For large checkpoints, the [PyTorch template](#connect-a-pytorch-checkpoint)
reads the file once and reuses the CPU weights across episodes.

For the class interface, `MODEL_ID` defaults to the file stem.
Declare the same `CHECKPOINT` file you load. RoboTouch hashes its bytes
and the Python source. Omit `CHECKPOINT` only for a code-only policy.
Use `MODEL_CONFIG` for extra settings such as an external code revision.
`CONSUMES_TACTILE` defaults to `True` and `SUPPORTS_MISSING_TOUCH` to `False`.
These flags describe capabilities and do not transform the observations.

If you already implement [`make_policy(scope)`](../../docs/policy-adapter.md),
export it instead of `MyPolicy` and add `TASK` or use `--task`.
Your factory supplies the identity and returns a fresh `api.ClosedLoopPolicy`.
For recurrent PyTorch models, see [episode hooks](../../docs/pytorch.md#weights-and-episode-state).

</details>

<details>
<summary>Existing Insert Hole factory, YAML and Python entry points</summary>

The original [Insert Hole module](insert_hole.py) still accepts an
importable `make_policy(scope)`. Set the following variables with
`UNIVTAC_ROOT` and run just one of these alternatives.

```sh
export ROBOTOUCH_ASSETS=/path/to/insert_hole
export ROBOTOUCH_RUNTIME=/path/to/new-runtime-folder
export PYTHONPATH="$PWD/examples/real_task${PYTHONPATH:+:$PYTHONPATH}"
export ROBOTOUCH_POLICY=your_package.insert:make_policy
robotouch evaluate --factory insert_hole:build_benchmark --output robotouch-output/my-insert-hole
```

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

The [task binding](../../src/robotouch/sdk/_univtac.py) uses the instruction, success predicate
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
