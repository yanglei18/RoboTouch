# Evaluate a new policy on UniVTAC

Start with a predictor you can already call in Python. You will give
RoboTouch one file that loads the predictor and translates between your
model and the robot. The same file runs one starting state or the full task.

[Set up the GPU](#prepare-the-inputs) · [Edit the adapter](#write-your-entry-point) · [Run one seed](#evaluate) · [Check the result](#read-your-results)

## Does my policy fit?

This example uses **Insert Hole**. The policy observes a Franka arm and
two tactile pads. Each action sets the next seven arm joint positions
and one shared finger position. The simulator takes 120 steps per second.

| What you already have | Where to start |
|---|---|
| An inference function or a model client that returns joint targets | [Copy the Python adapter](#write-your-entry-point). |
| A PyTorch network class and a raw `state_dict` | [Use the PyTorch loader](#connect-a-pytorch-checkpoint) in place of the Python adapter. |
| A model that returns poses, velocities, deltas or targets at another rate | Use the controller and timing from your trained system. If it cannot produce the required 120 Hz targets, [bind the appropriate backend](../../docs/guides/README.md#run-a-prepared-task-from-python). Reshaping the output alone changes the meaning of the action. |
| No trained model yet | [Run ACT](#check-one-seed-with-the-released-act-model) or [try the CPU demo](../../README.md#quick-start). |

## Prepare the inputs

For **Insert Hole**, you need a Linux GPU machine, the UniVTAC simulator
stack and the [task bundle](../../docs/guides/assets.md#task-files-for-local-evaluation).
The ACT example downloads its own model weights on request. You can skip
ACT entirely when evaluating your policy.

### 1. Set up the simulator environment

Start in a Linux Bash shell at the **RoboTouch repository root**. You need
an NVIDIA GPU, Git and a separate UniVTAC checkout. If you already have a
working UniVTAC environment, use **A**. If you have a standalone Isaac Sim
4.5 installation with Kit Python, use **B**. Starting from scratch? Get
the source below, then follow **A**.

**Get the UniVTAC source.** Set `UNIVTAC_ROOT` to the absolute, physical
path of your checkout. For a new checkout, choose an unused path outside
RoboTouch and run all four commands. For an existing checkout, run only
the export with your own path.

```bash
export UNIVTAC_ROOT="$HOME/UniVTAC"
git clone --no-checkout https://github.com/univtac/UniVTAC.git "$UNIVTAC_ROOT"
git -C "$UNIVTAC_ROOT" checkout --detach 05bcd3edb92237107efa40105292a24f1a9fd761
git -C "$UNIVTAC_ROOT" submodule update --init --recursive
```

ACT checks the Git origin, revision and clean working tree, including
untracked files. If your checkout differs, use a fresh copy at the pinned
revision. Keep weights, build outputs and results outside the checkout.
Both routes require UniVTAC's robot and scene assets. RoboTouch's
installation commands do not fetch them or install the simulator stack.

<details>
<summary><strong>A. Use a UniVTAC Python environment</strong></summary>

If you need to create one, follow
the pinned [requirements](https://github.com/univtac/UniVTAC/blob/05bcd3edb92237107efa40105292a24f1a9fd761/docs/Installation.md#requirements)
and [installation guide](https://github.com/univtac/UniVTAC/blob/05bcd3edb92237107efa40105292a24f1a9fd761/docs/Installation.md)
from `$UNIVTAC_ROOT`, skipping the clone step. Use UniVTAC's modified
`third_party/TacEx`. Activate the environment (`conda activate UniVTAC`
for the upstream default). Back at the RoboTouch root, install the package.

```bash
python -m pip install -e .
```

</details>

<details>
<summary><strong>B. Use standalone Isaac Sim 4.5</strong></summary>

Start with a fresh Bash shell and
the `UNIVTAC_ROOT` export above. RoboTouch creates `.venv-isaac` using
Kit Python 3.10. Supply Isaac Sim, Isaac Lab, cuRobo and the modified
TacEx with their dependencies first.

```bash
export ISAAC_PATH=/absolute/path/to/isaac-sim-4.5.0
export ISAACLAB_ROOT=/absolute/path/to/IsaacLab
export CUROBO_ROOT=/absolute/path/to/curobo
bash scripts/setup_isaac.sh
source scripts/activate_isaac.sh
```

Setup ends with a reminder to source the activation script. In later
shells, export all four paths and run only the `source` command. If the
path check fails, point `ISAAC_PATH` at the directory containing
`kit/python/bin/python3`, `kit/libcarb.so` and `setup_python_env.sh`.
The other roots must contain `source/` (Isaac Lab), `src/` (cuRobo)
and `third_party/TacEx/source/` (UniVTAC), respectively.

</details>

**Select a GPU (both routes).** If your environment already provides one
full GPU UUID, keep it. Otherwise run `nvidia-smi -L` and copy the full
`GPU-…` value of your assigned device. When set, `CUDA_VISIBLE_DEVICES`
must contain a single UUID. A numeric index or a list will fail the check.

```bash
export CUDA_VISIBLE_DEVICES=GPU-REPLACE-WITH-YOUR-ASSIGNED-UUID
python -m robotouch.cli --help
```

Look for `evaluate` in the help output. This checks the CLI installation.
The [one-seed example](#check-one-seed-with-the-released-act-model) starts
the simulator and exercises the scene.

On a minimal Linux server, an import error naming `libSM.so.6` or
`libXt.so.6` means the simulator needs native X11 libraries even in
headless mode. Use a simulator image with those libraries or ask your
administrator to provide them. On Ubuntu the packages are `libsm6` and
`libxt6`.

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
<summary>Standalone reference versions</summary>

The reference run used standalone Isaac Sim 4.5.0, Kit Python 3.10.15,
Isaac Lab 0.41.3, cuRobo 0.7.7, TacEx 0.1.0 and PyTorch 2.7.0+cu128.
The setup script pins pip 25.3, NumPy 1.26.0 and typing-extensions 4.16.0
in `.venv-isaac`.

</details>

### 2. Install the task inputs

**Using ACT?** Skip to the [one-command example](#check-one-seed-with-the-released-act-model).
It handles this step for you. For your own policy, prepare Insert Hole
once from the [included bundle](../../resources/RoboTouch-120Hz-tasks.zip).

```bash
python scripts/prepare_assets.py --task insert_hole
```

To prepare all eight tasks, replace `--task insert_hole` with `--all`. Each
`assets/<task>/` folder contains two files. The protocol sets the starting
states, condition order and fault parameters. The rest reference contains
the matching no-contact tactile images. For other locations and original
archives, see the [asset guide](../../docs/guides/assets.md).

## Connect an existing predictor

### Install your model

The [project layout](../../README.md#project-layout) puts your model
checkout at `../my_model` and its RoboTouch adapter at
`examples/real_task/my_model_policy.py`. Replace the package name and
paths with yours. Run commands from the RoboTouch root in the **same
Python environment as the simulator**.

| Model repository | What to run in the simulator environment |
|---|---|
| A Python package with `pyproject.toml` or `setup.py` | `python -m pip install -e ../my_model` |
| A standalone `inference.py` with a requirements file | [Keep the adapter beside the script](#standalone-predictor). |
| A predictor already importable in this environment | Keep that installation and use its normal import in the adapter. |

Installing the code and obtaining a checkpoint are separate steps.
Download your trained weights from their original source or use your
training output. Point `CHECKPOINT` at that file. Keep the matching
normalization statistics, tokenizer or encoder with the predictor.
RoboTouch downloads weights automatically for [the ACT example](#check-one-seed-with-the-released-act-model).

### Standalone predictor

If `inference.py` is a plain Python file without an installable package,
put the adapter in the same directory as that script and `policy.pt`.
RoboTouch adds the adapter's directory to the import path for the run.

```bash
python -m pip install -r ../my_model/requirements.txt
cp -n examples/real_task/new_policy.py ../my_model/robotouch_policy.py
```

Keep the template's local import and checkpoint path. Use
`--model ../my_model/robotouch_policy.py` in all commands below.
Skip the next copy command.

### Write your entry point

For an installed package, copy [new_policy.py](new_policy.py) once beside
[ACT](act_univtac.py). If you followed the project README, edit that copy.

```bash
cp -n examples/real_task/new_policy.py examples/real_task/my_model_policy.py
```

**1. Load your policy.** Set `TASK`, `MODEL_ID` and `CHECKPOINT` in the
copy. In the [packaged example](../../README.md#your-trained-policy),
replace the import inside `__init__` with
`from my_model.inference import load_policy` and set
`CHECKPOINT = Path("../my_model/policy.pt").resolve()` from the RoboTouch root.
Use your real loader and arguments. The file it loads must match
`CHECKPOINT`, which RoboTouch hashes for the report.

If your training project exposes only a PyTorch class and a raw weight
file, use the [state dictionary loader](#connect-a-pytorch-checkpoint)
in place of this adapter. It instantiates your class, loads the weights
and calls your network on a batch of camera, touch and state tensors.

RoboTouch creates a new `MyPolicy()` for every condition. Load the weights
once in that constructor and reuse them across predictions. For a model
that uses language or action history, use `reset(context)` to read
`context.instruction` and `commit(execution)` to track executed actions.
See [policy callbacks](../../docs/extend/policy.md#connect-a-model).

**2. Supply your model's inputs.** Map the following read-only values to
the arguments your model expects. Keep the same camera order, color space,
crop, scaling and state normalization used in training.

| Value in `predict(self, obs)` | Insert Hole input before your preprocessing |
|---|---|
| `obs.vision["top"]` | Head RGB, `uint8[270,480,3]` |
| `obs.vision["wrist_l"]` | Wrist RGB, `uint8[270,480,3]` |
| `obs.sensor("left").payload` | Left tactile RGB, `uint8[240,320,3]` or `None` |
| `obs.sensor("right").payload` | Right tactile RGB, `uint8[240,320,3]` or `None` |
| `obs.proprio` | `float32[8]`, measured arm joints 1–7 followed by finger joint 1 |

Touch has already passed through the selected fault. A1 removes the
stream and A2 erases bursts of frames. If your predictor uses a missing
token or a mask, construct it here. Keep `SUPPORTS_MISSING_TOUCH = True`
only if your inference path handles missing samples. Otherwise set it to
`False` and retain the explicit rejection in the template. That flag alone
cannot teach the policy how to handle absence. Never retrieve clean touch
to fill a missing sample.

**3. Return robot actions.** Convert the prediction back to absolute
positions in simulator units. Return a finite floating NumPy array with
shape `[8]` or `[H, 8]`. Each row contains arm joints 1–7 followed by
the shared finger target, in the range `[0, 0.039]` for that final value.
Check the [task's joint limits](../../src/robotouch/integrations/univtac_backend/tasks_v1.json).
Return exactly the steps your controller would execute before replanning.

### Example with a model that predicts 16 steps

Suppose your own `act` method consumes the delivered images, handles
missing fingers and returns absolute targets in a PyTorch tensor shaped
`[1, 16, 8]`. During deployment it executes four steps before replanning.
Keep the loader and missing-input check in the template. Replace the
`self.model.predict(...)` call and return statement with these lines.

```python
chunk = self.model.act(
    cameras=(obs.vision["top"], obs.vision["wrist_l"]),
    tactile=(left, right),
    state=obs.proprio,
)
return chunk[0, :4].detach().cpu().numpy()  # [4, 8]
```

The first index removes the batch dimension. Four rows give the simulator
four actions before the next policy query, about 33 ms at 120 Hz. If
your model replans every step, return `chunk[0, 0]` converted to NumPy.
For normalized outputs, apply the inverse transform from training first.

## Evaluate

From the repository root in your simulator environment, start with one
seed. Only load an adapter you trust. Python executes the file locally.

```sh
robotouch evaluate --model examples/real_task/my_model_policy.py --first-group --output robotouch-output/my-first
```

The terminal should show `insert_hole`, `frozen_local` and 15 planned episodes.
Open `robotouch-output/my-first/report.html`. **Matched 1/1** means the
runner collected a usable outcome for Clean and each of the 14 faults.
If you see **0/1**, start with the [diagnostics](#troubleshooting).
Before scaling up, [look at the first group's rows](#read-your-results).

When you are ready to evaluate all 100 starting states, start a fresh run.

```sh
robotouch evaluate --model examples/real_task/my_model_policy.py
```

The protocol sets the seeds and order. This command runs 1,500 episodes
and includes the first seed again. To continue an interrupted run, see
[checkpointing](../../docs/guides/resume.md).

<details>
<summary>Choose another task or a different folder</summary>

Set `TASK` in the file or override it with `--task`. Only select a task
your model supports. For Lift Can, supply its own trained policy and task
files.

```sh
robotouch evaluate --model examples/real_task/my_model_policy.py --task lift_can --assets assets/lift_can
```

The [task registry](../../src/robotouch/integrations/univtac_backend/tasks_v1.json)
contains `grasp_classify`, `insert_HDMI`, `insert_hole`, `insert_tube`,
`lift_bottle`, `lift_can`, `pull_out_key` and `put_bottle_in_shelf`.
Names are case sensitive. Each command selects one task.

- The task folder comes from `--assets`, then `ROBOTOUCH_ASSETS`, then
  `assets/<task>`. Both bundle files must belong to the selected task.
- Use `--output PATH` for a specific new results folder. Otherwise each
  run gets its own folder under `robotouch-output/`. For [resume](../../docs/guides/resume.md)
  set both `--output` and `--run-id` on the first call.
- Each native launch gets a fresh runtime folder inside `ROBOTOUCH_RUNTIME`
  or `robotouch-output/.runtime/`. Keep it separate from the report.
  If you set `CUDA_VISIBLE_DEVICES`, provide the full UUID of one GPU.

</details>

## Read your results

On a desktop, **`report.html`** opens automatically. The page works offline.
Use `--no-open` to skip the browser. Over SSH, copy the printed results
folder to your computer and open `report.html` there.

Start with the first seed in `per_seed.csv`. These entries answer different questions.

| Question | What to read |
|---|---|
| Did my policy run? | Look for your `model` ID and positive `queries` and `actions` on Clean. An `execution_error` calls for the original Python exception. |
| Did a fault change what reached the policy? | Compare `changed_queries` with `queries` and check `delivery_valid`. A positive count shows a difference before model preprocessing. Only your predictor can confirm which channels it uses. |
| Did the robot succeed? | Read `outcome`. A `task_failure` can have valid delivery. For `policy_invalid_action`, revisit the output shape, units and joint limits. |
| Are the scores comparable? | Check `status` for all 15 rows. If an episode is `not_triggered`, inspect `validation_codes` and the [replay](../../docs/guides/replay.md) if recorded. |

After the full evaluation, use the HTML report.

1. **Matched** tells you how many starting states have all 15 valid
   outcomes. A failed insertion counts as an outcome. A missing run
   leaves a gap.
2. **Clean success** and **Faulty success** show how often the policy
   succeeds with normal and disrupted touch. Find the largest relative
   loss under **Worst fault**.
3. For incomplete groups, look at **Episode diagnostics** and the
   exclusions in `summary.json`. Compare models on the same matched
   seeds. See [how the scores are computed](../../docs/guides/results.md).

For a native paired run, check `per_seed.csv`. Within each seed, Clean
records one `canonical_reset` and the 14 faults use `snapshot_replay`.
Look for `reset_exact=True` and a shared `snapshot_sha256` across all 15
rows. Separate simulator launches can produce different starting states
even with the same seed. Compare `reset_sha256` and `snapshot_sha256`
before comparing individual trajectories across runs.

For robustness, open `per_fault.csv`. Each row compares the Clean and
faulty success rates on matched seeds. The [metric guide](../../docs/guides/results.md#reading-the-numbers)
explains relative drops and how to interpret a zero Clean rate. Compare
policies on the same task and the same matched seeds.

This is a local report (`frozen_local`). Formal campaign acceptance is separate.

## Connect a PyTorch checkpoint

For a stateless `torch.nn.Module` with a raw `state_dict`, start with the
[RGB adapter](rgb_policy.py). Copy it **once** to a new file to create
the factory entry point. Choose a fresh destination. The file should export
only one entry point, either `make_policy` or `MyPolicy`.

```sh
cp -n examples/real_task/rgb_policy.py ../my_model/robotouch_policy.py
```

Append this block to that copy. Replace the example network class, model
ID and training settings with your own. This example assumes your model
directory contains `network.py` and `policy.pt`. Use PyTorch 2.6 or later
in the 2.x series.

```python
from network import InsertionNet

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
training pipeline. If your module takes keyword arguments, adapt its
`forward` method in a wrapper so it accepts the dictionary shown below. The template uses a black frame for missing touch.
Keep that behavior only if your model was trained for it. Then run
[the same evaluation command](#evaluate) with
`--model ../my_model/robotouch_policy.py` to select this factory.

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

## Check one seed with the released ACT model

With the [simulator environment](#1-set-up-the-simulator-environment) active, run this command from the RoboTouch checkout.

```bash
python scripts/run_act.py --task insert_hole
```

RoboTouch prepares the task, fetches the [matching ACT files](https://huggingface.co/datasets/byml/UniVTAC/tree/e1aee7b0c95543b535e0146b2de3ee1bc6ddaabd/checkpoints)
(about 548 MB on the first run), checks their SHA-256 hashes and calls the
same `robotouch evaluate` command as a custom policy. The
[ACT adapter](act_univtac.py) uses the selected checkpoint's task and fills
missing fingertip images with zeros at native resolution.

The first run creates these inputs under the RoboTouch checkout.

| Directory | What the script puts there |
|---|---|
| `assets/insert_hole/` | Task protocol and paired rest images |
| `.robotouch/weights/act/` | The shared `encoder.pth` and task-specific `insert_hole/univtac/policy_last.ckpt` and `dataset_stats.pkl` |
| `.robotouch/act/insert_hole/` | The artifact manifest and ACT integration configuration |

`--prepare-only` stops after preparing those files. To start the evaluation,
run the command without that flag. The script passes
`examples/real_task/act_univtac.py` to the same `--model` interface used
by your own adapter.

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

### Trace one ACT prediction

For Insert Hole, follow the left fingertip from the simulator to the next
motion. The same code handles Clean and all 14 faults.

1. [`run_act.py`](../../scripts/run_act.py) calls [`prepare_act.py`](../../scripts/prepare_act.py)
   to prepare and verify the released assets. It sets `ROBOTOUCH_ACT_CONFIG`
   and passes [`act_univtac.py`](act_univtac.py) to `--model`.
   Its `make_policy(scope)` creates fresh ACT state for each episode.
2. [`session.py`](../../src/robotouch/session.py) delivers the tactile
   observation. If the left image is absent, ACT's
   [`ZeroFillTactilePolicy`](../../src/robotouch/model_support/policies/tactile_availability.py)
   supplies a black `240 × 320 × 3` image to the model.
3. [`OfficialUniVTACACTPolicy._encode`](../../src/robotouch/model_support/policies/univtac_official_act.py)
   maps the left and right pads to `tac_left` and `tac_right`, the head
   camera to `cam_high`, and the eight joint positions to `qpos`.
   [Image preprocessing](../../src/robotouch/model_support/policies/act.py)
   converts RGB to channel-first arrays. Only the camera uses ImageNet
   normalization.
4. [`act_runtime.py`](../../src/robotouch/model_support/act_runtime.py)
   calls the upstream ACT predictor. It uses a 50-step chunk with temporal
   aggregation. The adapter returns one `float32[1, 8]` joint target.
   [`engine.py`](../../src/robotouch/engine.py) sends it to the simulator.
   The next observation reflects that motion.

When replacing ACT, use your model's camera selection, missing-input
behavior and action timing. Keep fault delivery and scoring unchanged.

### Offline ACT

If the GPU machine cannot reach Hugging Face, download the three Insert
Hole files on a connected machine. Run this from the RoboTouch checkout.
It creates a new `ACT` directory next to the checkout. An existing
directory is left untouched.

```bash
(
  set -e
  base=https://huggingface.co/datasets/byml/UniVTAC/resolve/e1aee7b0c95543b535e0146b2de3ee1bc6ddaabd/checkpoints
  mkdir ../ACT
  mkdir -p ../ACT/insert_hole/univtac
  for file in encoder.pth insert_hole/univtac/policy_last.ckpt insert_hole/univtac/dataset_stats.pkl
  do
    curl -fL --retry 2 --proto '=https' --proto-redir '=https' -o "../ACT/$file" "$base/$file"
  done
)
```

Copy the entire `ACT` directory next to the RoboTouch checkout on the GPU
machine. Preserve the subdirectories. In the simulator shell, run the
first command to check the files against the [pinned hashes](../reproduction/model-lineage.json).
After `ACT ready`, the second command runs one group without downloading weights.

```bash
python scripts/run_act.py --task insert_hole --weights ../ACT --prepare-only
python scripts/run_act.py --task insert_hole --weights ../ACT --no-open --output robotouch-output/act-first
```

If a hash differs, replace the affected file with the pinned copy.
If you already prepared a different weight location in this checkout,
use the original location or use a fresh checkout. The generated
configuration records absolute paths.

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

## Troubleshooting

If the simulator stops early, look for the first Python exception above
`Partial report` and the failed row in `per_seed.csv`. Kit can return a
zero exit code during shutdown even after an import failure. For a single
complete group, expect `[15/15]` followed by `matched groups 1/1`.

| Symptom | What to do |
|---|---|
| `No module named inference` | Edit the loader import in `robotouch_policy.py`. The template uses your model's own inference module. Install your package in the simulator environment if it lives elsewhere. |
| Clean runs, but A1 or A2 fails | Check how the predictor handles a missing fingertip. The adapter can receive `None` even when the RGB cameras are active. |
| `ACT ready` with no episode progress | Check whether you used `--prepare-only`. On a first simulation launch, Isaac Sim may spend several minutes building its caches before Clean finishes. |
| `libuipc_constitution.so` or `liburdfdom_*.so` is missing | For standalone Kit Python, source `scripts/activate_isaac.sh` in the evaluation shell. It adds the installed UIPC and cmeel library directories. If the files are absent, complete the UniVTAC dependency installation first. |
| `Output already exists` | Use a new output directory or omit `--output`. Existing reports are preserved. |
| `[15/15]` with `matched groups 0/1` | Check `exclusions` in `summary.json` and the [episode statuses](../../docs/guides/results.md) before comparing scores. |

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

If you already implement [`make_policy(scope)`](../../docs/extend/policy.md),
export it instead of `MyPolicy` and add `TASK` or use `--task`.
Your factory supplies the identity and returns a fresh `api.ClosedLoopPolicy`.
For recurrent PyTorch models, see [episode hooks](../../docs/extend/pytorch.md#weights-and-episode-state).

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
