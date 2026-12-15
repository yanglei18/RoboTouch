# Evaluate your model on UniVTAC

**One file → one command → one report.** Your model chooses the next
action. RoboTouch runs the simulator, applies each tactile fault and
records whether the robot succeeds.

[Set up](#prepare-the-inputs) · [Run the ACT example](#check-one-seed-with-the-released-act-model) · [Add your model](#write-your-entry-point) · [Read the report](#read-your-results)

**No simulator yet?** Try the [CPU quick start](../../README.md#quick-start).
It uses a synthetic contact task with one seed and no cameras.

## Prepare the inputs

For **Insert Hole**, you need a Linux GPU machine, the UniVTAC simulator
stack and the [task bundle](../../docs/external-assets.md#task-files-for-local-evaluation).
The ACT example downloads its own model weights on request. You can skip
ACT entirely when evaluating your policy.

### 1. Set up the simulator environment

Use the commands below from the **RoboTouch repository root**. Keep
UniVTAC, its scene and robot assets, and the model weights separate from
the RoboTouch checkout.

**Already running UniVTAC?** In that environment, install RoboTouch with pip.

```bash
export UNIVTAC_ROOT=/absolute/path/to/UniVTAC
python -m pip install -e .
```

**Using standalone Isaac Sim 4.5?** Start a fresh Bash shell. The scripts
reuse your installed simulator and create a separate RoboTouch environment.

```bash
export ISAAC_PATH=/absolute/path/to/isaac-sim-4.5.0
export ISAACLAB_ROOT=/absolute/path/to/IsaacLab
export CUROBO_ROOT=/absolute/path/to/curobo
export UNIVTAC_ROOT=/absolute/path/to/UniVTAC

bash scripts/setup_isaac.sh
source scripts/activate_isaac.sh
```

Run setup once. In later shells, export the four paths and source
`scripts/activate_isaac.sh` again. On a shared machine, select the GPU
assigned to you by its full UUID from `nvidia-smi -L`.

```bash
export CUDA_VISIBLE_DEVICES=GPU-REPLACE-WITH-YOUR-FULL-UUID
```

<details>
<summary>Resume an interrupted setup or install from local wheels</summary>

If a package download times out, rerun the setup command in the same
checkout. It resumes only its own unfinished environment with the same Kit
Python path. It leaves completed environments alone.

For offline installation, collect the wheels on a connected Linux machine
with the same architecture and Python 3.10. Copy the folder to the GPU
machine. This assumes the external simulator stack is already installed.

```bash
# Connected machine
python3.10 -m pip download --only-binary=:all: --dest robotouch-wheels \
  pip==25.3 hatchling==1.27.0 editables==0.6 tomli==2.5.0 \
  numpy==1.26.0 typing-extensions==4.16.0

# GPU machine, after exporting the four roots
bash scripts/setup_isaac.sh --wheelhouse /path/to/robotouch-wheels
source scripts/activate_isaac.sh
```

Use `--weights /path/to/ACT` with `scripts/run_act.py` to keep inference
assets local too.

</details>

<details>
<summary>Simulator versions and the UniVTAC source required by ACT</summary>

The reference run used standalone Isaac Sim 4.5.0, Kit Python 3.10.15,
Isaac Lab 0.41.3, cuRobo 0.7.7, TacEx 0.1.0 and PyTorch 2.7.0+cu128.
Install these external components and [UniVTAC](https://github.com/univtac/UniVTAC/tree/05bcd3edb92237107efa40105292a24f1a9fd761)
with its scene and robot assets first. The setup script uses Kit Python 3.10
and pins pip 25.3, NumPy 1.26.0 and typing-extensions 4.16.0 in
`.venv-isaac`. It leaves existing environments alone.

ACT checks the UniVTAC Git origin, commit and working tree. For a fresh
checkout, use a new path outside RoboTouch.

```bash
git clone --no-checkout https://github.com/univtac/UniVTAC.git "$UNIVTAC_ROOT"
git -C "$UNIVTAC_ROOT" checkout --detach 05bcd3edb92237107efa40105292a24f1a9fd761
git -C "$UNIVTAC_ROOT" submodule update --init --recursive
```

Use the physical checkout path and keep it clean, including untracked
files. Keep ACT weights and generated files outside it. Cloning the source
alone leaves the simulator installation and scene assets to prepare.

</details>

### 2. Install the task inputs

**Using ACT?** Skip to the [one-command example](#check-one-seed-with-the-released-act-model).
It handles this step for you. For your own policy, prepare all eight
tasks once from the [included bundle](../../resources/RoboTouch-120Hz-tasks.zip).

```bash
python scripts/prepare_assets.py --all
```

For one task, replace `--all` with `--task insert_hole`. Each
`assets/<task>/` folder contains two files. The protocol sets the starting
states, condition order and fault parameters. The rest reference contains
the matching no-contact tactile images. For other locations and original
archives, see the [asset guide](../../docs/external-assets.md).

### Check one seed with the released ACT model

With the simulator environment active, run this command from the checkout.

```bash
python scripts/run_act.py --task insert_hole
```

RoboTouch prepares the task, fetches the [matching ACT files](https://huggingface.co/datasets/byml/UniVTAC/tree/e1aee7b0c95543b535e0146b2de3ee1bc6ddaabd/checkpoints)
(about 548 MB on the first run), checks their SHA-256 hashes and calls the
same `robotouch evaluate` command as a custom policy. The
[ACT adapter](act_univtac.py) uses the selected checkpoint's task and fills
missing fingertip images with zeros at native resolution.

Expect **one starting state, Clean and 14 faults**. Open the printed
`report.html` link. A matched count of `1/1` means the 15 outcomes can be
compared. Check each condition's success value separately.

| To do this | Use this command |
|---|---|
| Prepare without starting Isaac Sim | `python scripts/run_act.py --task insert_hole --prepare-only` |
| Use local weights on a headless machine | `python scripts/run_act.py --task insert_hole --weights /path/to/ACT --no-open` |
| Try a different task | `python scripts/run_act.py --task lift_can` |
| Run all **1,500 episodes** of one task | `python scripts/run_act.py --task lift_can --full` |

Use one of `grasp_classify`, `insert_HDMI`, `insert_hole`, `insert_tube`,
`lift_bottle`, `lift_can`, `pull_out_key` or `put_bottle_in_shelf`.
Each task has its own weights and statistics. All eight share one encoder.
For FTP-1 and N0-TWAM, use the [server adapter guide](other_models.md).

<details>
<summary>Use the SDK directly with local weights or an existing configuration</summary>

Place a trusted copy of the weights in the layout below. Use
`--download` instead of `--weights /path/to/ACT` to fetch the public files.

```text
ACT/
  encoder.pth
  insert_hole/univtac/
    policy_last.ckpt
    dataset_stats.pkl
```

```bash
python scripts/prepare_assets.py --task insert_hole
python scripts/prepare_act.py --task insert_hole --weights /path/to/ACT
export ROBOTOUCH_ACT_CONFIG="$PWD/.robotouch/act/insert_hole/integration_config.json"
robotouch evaluate --model examples/real_task/act_univtac.py --first-group
```

If you have a matching config, point `ROBOTOUCH_ACT_CONFIG` to its
absolute path and skip `prepare_act.py`. The generated config and manifest
store absolute paths under `.robotouch/act/<task>/`. If the checkout or
weights move, pass a fresh `--output` folder to `prepare_act.py` and copy
the printed exports. The installer preserves conflicting files.
The older `act_insert_hole.py` entry point still requires Insert Hole.

</details>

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

To start with just the first seed, add `--first-group`. A custom 120 Hz
policy should return absolute joint targets. For other rates or
end-effector actions, use a [compatible task binding](../../docs/local-runs.md#use-your-own-model).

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
