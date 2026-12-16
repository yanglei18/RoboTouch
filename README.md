<h1 align="center"><img src="docs/figures/mark.svg" width="36" height="36" alt=""> RoboTouch</h1>

<p align="center">
  <strong>Benchmarking the Robustness of Visuo-Tactile Manipulation<br>
  under Tactile Observation Failures</strong><br>
  Technical report · December 2026
</p>

<p align="center">
  Lei&nbsp;Yang<sup>1</sup>, Ziyang&nbsp;Liu<sup>2</sup>, Ziying&nbsp;Song<sup>1,†</sup>, Lei&nbsp;Ye<sup>1</sup>, Jiangtao&nbsp;Su<sup>1</sup>, Zhuoran&nbsp;Xu<sup>3,†</sup>,<br>
  Jian&nbsp;Jin<sup>4</sup>, Zhengxian&nbsp;Chen<sup>2</sup>, Shaoqing&nbsp;Xu<sup>5</sup>, Yulu&nbsp;Gao<sup>6</sup>, Haibao&nbsp;Yu<sup>7</sup>, Yuanpei&nbsp;Chen<sup>3</sup>
</p>

<p align="center">
  <sup>1</sup>Nanyang Technological University &nbsp;·&nbsp; <sup>2</sup>Tsinghua University &nbsp;·&nbsp; <sup>3</sup>PsiBot<br>
  <sup>4</sup>China Academy of Information and Communications Technology &nbsp;·&nbsp; <sup>5</sup>University of Macau<br>
  <sup>6</sup>Beihang University &nbsp;·&nbsp; <sup>7</sup>University of Hong Kong &nbsp;·&nbsp; <sup>†</sup>Co-corresponding authors
</p>

<p align="center">
  <a href="https://yanglei18.github.io/RoboTouch-Project/"><strong>Project Page</strong></a> &nbsp;·&nbsp;
  <a href="https://yanglei18.github.io/RoboTouch-Project/assets/RoboTouch.pdf"><strong>Paper (PDF)</strong></a> &nbsp;·&nbsp;
  <a href="docs/benchmark.md#paper-summary">Paper Summary</a> &nbsp;·&nbsp;
  <a href="docs/faults/README.md">Fault Atlas</a>
</p>

**Would your robot still succeed if its fingertips reported the wrong contact?**
RoboTouch runs a manipulation policy from the same starting state 15 times,
once with clean touch and once for each of 14 tactile faults. Only the
tactile input is perturbed. The policy acts on what it receives, so each
run can follow a different trajectory.

<picture>
  <source media="(prefers-reduced-motion: reduce)" srcset="docs/figures/faults-still.webp">
  <img src="docs/figures/faults.webp" width="100%" alt="Put Bottle in Shelf. The head and wrist cameras and both clean fingertips play above synchronized views of all 14 faults on the right tactile channel.">
</picture>

*One recorded grasp, replayed under 14 faults.* Watch the right fingertip
as the bottle leaves the gripper. F6 leaves a fading imprint. T2 holds
an old frame. The animation runs at half speed.
[Full-speed video](docs/figures/faults.mp4) · [How to read the replay](docs/faults/README.md#reading-the-replay)

The [technical report](docs/benchmark.md#task-coverage) covers **eight tasks and four policies**.
In your own evaluation, you can trace a score back to each starting state
and compare how the robot responded under Clean and each fault.

<a id="evaluate-your-model"></a>

## How do I evaluate a new model?

**Start with the line in your own code that predicts the next action.**
Keep that call, your weights, preprocessing and action decoder. RoboTouch
takes over the loop that reads sensors, runs the robot in simulation and
scores the episode. Add **one Python file in your model repository**.

| What do you have? | Start here |
|---|---|
| A working predictor and trained weights | [Connect your policy below](#your-trained-policy) |
| A PyTorch class and a raw `state_dict` | [Load your network and map its tensors](examples/real_task/README.md#connect-a-pytorch-checkpoint) |
| A different robot or simulator | [Connect the simulator and define its actions](docs/extend/policy.md#connect-a-simulator) |
| No model yet | [Run the complete CPU example](#quick-start) or [try ACT on a GPU](#try-a-trained-policy) |

<a id="your-trained-policy"></a>
<a id="gpu-setup"></a>

### Connect your trained policy to UniVTAC

**Before integration.** Find the inference call in your evaluation script.
Suppose your project has an `inference.py` module that loads a policy
with an `act` method. A step in your Insert Hole loop might look like this.

```python
from inference import load_policy

policy = load_policy("policy.pt")
# Inside your existing loop, after reading the sensors
target = policy.act(cameras=(head, wrist), tactile=(left, right), state=qpos)
env.step(target)
```

**After integration.** Keep `policy.act`. RoboTouch calls your adapter's
`predict(obs)` to get a target, then calls the simulator to execute it.
The next observation depends on that action.

| In your evaluation script | In a RoboTouch run |
|---|---|
| Load the checkpoint | Call your loader in `MyPolicy.__init__` once per episode. |
| Read cameras, fingertips and joints | Read `obs` in `predict`. RoboTouch has already applied the selected tactile fault. |
| Call `policy.act(...)` | Use the same call with the inputs from `obs`. |
| Call `env.step(target)` and check success | Return the target. RoboTouch handles execution, resets and scoring. |

#### 1. Put the adapter beside your model

```text
RoboTouch/                  Run the commands from here
my_model/
    inference.py            Your existing model loader and predictor
    policy.pt               Your trained checkpoint
    requirements.txt        Your model dependencies, if needed
    robotouch_policy.py     Add this file
```

If you are starting in the directory containing `my_model/`, get RoboTouch
beside it. Skip these two commands if you are already in the checkout.

```bash
git clone --depth 1 https://github.com/yanglei18/RoboTouch.git
cd RoboTouch
```

On Linux, [set up UniVTAC and Isaac Sim](examples/real_task/README.md#1-set-up-the-simulator-environment)
and activate that environment. Back in `RoboTouch/`, install your
[model dependencies](examples/real_task/README.md#install-your-model)
in the same environment and prepare the task.

```bash
python -m pip install -e .
python -m pip install -r ../my_model/requirements.txt
python scripts/prepare_assets.py --task insert_hole
cp -n examples/real_task/new_policy.py ../my_model/robotouch_policy.py
```

For a packaged model, replace the second command with
`python -m pip install -e ../my_model`. Skip it if the predictor is already installed.

#### 2. Connect your inference call

Edit the [copied file](examples/real_task/new_policy.py). The template
uses five named arguments. Here we adapt it to the `act` method above,
which takes two image pairs and the joint positions. This example assumes
`act` accepts missing tactile images and returns absolute NumPy joint targets.

```python
from pathlib import Path

import numpy as np
from inference import load_policy  # Replace with your project's import.

TASK = "insert_hole"
MODEL_ID = "my-insertion-policy"
CHECKPOINT = Path(__file__).resolve().with_name("policy.pt")
SUPPORTS_MISSING_TOUCH = True  # Only if your predictor accepts missing touch.


class MyPolicy:
    def __init__(self):
        self.model = load_policy(CHECKPOINT)  # Once per episode.

    def predict(self, obs):
        target = self.model.act(
            cameras=(obs.vision["top"], obs.vision["wrist_l"]),
            tactile=(obs.sensor("left").payload, obs.sensor("right").payload),
            state=obs.proprio,
        )
        return np.asarray(target, dtype=np.float32)
```

- **Load.** Use your own import and constructor. Set `CHECKPOINT` to the
  weights you actually load. RoboTouch records their hash in the report.
- **Inputs.** Match your model's [camera order, tactile inputs and normalization](examples/real_task/README.md#write-your-entry-point).
  A1 and A2 can deliver `None`. Use your policy's missing-input behavior.
  For example, C1 can swap the two fingertip images. Reading clean sensors
  again inside `predict` would undo that swap.
- **Actions.** Return a floating NumPy array of shape `[8]` or `[H, 8]`.
  Each row sets seven arm joints and one shared finger position at 120 Hz.
  Undo action normalization first. See [how to return an action chunk](examples/real_task/README.md#example-with-a-model-that-predicts-16-steps)
  or [what to do for poses, deltas and other rates](examples/real_task/README.md#does-my-policy-fit).

#### 3. Evaluate one starting state

Pass the **Python file** to `--model`. RoboTouch loads it by path, so you
can keep the model in your own repository without registering it here.

```bash
robotouch evaluate --model ../my_model/robotouch_policy.py --first-group --output robotouch-output/my-first
```

Open `robotouch-output/my-first/report.html`. **Matched 1/1** means Clean and
all 14 faults produced usable outcomes. In [`per_seed.csv`](examples/real_task/README.md#read-your-results),
check your model ID, positive `queries` and `actions`, and `delivery_valid`.
On fault rows, `changed_queries` counts how often the input changed before
your model's preprocessing. Use `--no-open` on a server or add
[`--record`](docs/guides/replay.md) to a fresh run for frame-by-frame replay.

**Run all 100 starting states** with the same file. This starts a fresh
1,500-episode evaluation, including the first seed again.

```bash
robotouch evaluate --model ../my_model/robotouch_policy.py
```

<a id="get-the-code"></a>
<a id="quick-start"></a>

### Run the complete example on CPU

Copy this block into a Linux or macOS terminal with Python 3.10–3.12.
It installs RoboTouch and a separate [PyTorch model package](examples/new_model/),
writes its fixed demonstration weights and runs all 15 conditions.

```bash
git clone --depth 1 https://github.com/yanglei18/RoboTouch.git
cd RoboTouch
python3 -m venv .venv
source .venv/bin/activate

python -m pip install -e .
python -m pip install -e ./examples/new_model
python examples/new_model/save_weights.py

robotouch evaluate --model examples/new_model/robotouch_policy.py --output robotouch-output/first-run
```

Open **`robotouch-output/first-run/report.html`**. Look for `tiny-touch` and
`matched groups 1/1`. This CPU controller balances two tactile readings in
a synthetic task. Its fixed weights make the example reproducible without
training or a simulator installation. [See why a sensor swap changes its actions](docs/README.md).

### How the model gets called

Trace one prediction through the working example. The [adapter](examples/new_model/robotouch_policy.py)
imports [`load_policy`](examples/new_model/tiny_touch/inference.py), which builds
the network and loads `policy.pt`. The [standalone Python call](examples/new_model/README.md#the-adapter-side)
uses the same predictor without RoboTouch. The synthetic task supplies two
tactile images and joint positions. The UniVTAC task also supplies cameras.

<a id="try-a-trained-policy"></a>

### Run ACT with official weights

In the [GPU environment](examples/real_task/README.md#1-set-up-the-simulator-environment),
this command prepares Insert Hole, fetches and verifies the official ACT
weights, and evaluates the first seed.

```bash
python scripts/run_act.py --task insert_hole --output robotouch-output/act-first
```

The first download is about 548 MB. [See where the files go](examples/real_task/README.md#check-one-seed-with-the-released-act-model).
`ACT ready` means the inputs are ready. Wait for `[15/15]` and check
`robotouch-output/act-first/report.html`.
[Offline setup](examples/real_task/README.md#offline-act) · [FTP-1 and N0-TWAM](examples/real_task/other_models.md)

<a id="python-api"></a>

<details>
<summary>Other ways to try RoboTouch without installing PyTorch</summary>

After installing just RoboTouch, run the [NumPy policy](examples/my_policy.py)
or use the built-in demo from Python. Each invocation creates a fresh report.

```bash
robotouch evaluate --model examples/my_policy.py
```

```python
from robotouch import Benchmark

run = Benchmark.demo().evaluate()
print(run.report_path)
```

[Pass a prediction function](docs/guides/README.md#pass-your-own-prediction-function) · [Apply a fault to RGB images](docs/faults/images.md)

</details>

<a id="read-results"></a>

## Read the report

Open `report.html` in the run folder. Start with three questions.

1. **Did the comparison finish?** Matched 1/1 means the starting state has
   a valid outcome for all 15 conditions. A failed grasp counts as an
   outcome. For 0/1, open **Episode diagnostics** first.
2. **Which fault hurt the most?** Compare **Clean success** and **Faulty
   success**, then find **Worst fault**. A single seed shows one example.
   Use the full run to estimate success rates.
3. **What happened in that episode?** Find the seed and condition in
   `per_seed.csv`. If recording was enabled, follow the replay link to
   compare the clean and delivered fingertip images.

**How much robustness did the policy lose?** In `per_fault.csv`, compare
each fault with Clean on the same matched starting states. For example,
a fall from 80% to 60% is **20 percentage points** or a **25% relative drop**.
When Clean is zero the relative drop is undefined.

Read the CPU report in Python without running the policy again.
For your trained policy, change the path to `robotouch-output/my-first`.

```python
from robotouch import Results

run = Results.load("robotouch-output/first-run")
print(run.summary()["coverage"])
print(run.replay_path)  # None if recording was off
```

[User guide](docs/README.md) · [Report fields and export](docs/guides/results.md) · [Troubleshooting](examples/real_task/README.md#troubleshooting) · [Extend RoboTouch](docs/extend/README.md)

## Citation

If you use RoboTouch in your research, please cite the [December 2026 technical report](https://yanglei18.github.io/RoboTouch-Project/assets/RoboTouch.pdf).

```bibtex
@misc{yang2026robotouch,
  title        = {{RoboTouch}: Benchmarking the Robustness of Visuo-Tactile Manipulation under Tactile Observation Failures},
  author       = {Yang, Lei and Liu, Ziyang and Song, Ziying and
                 Ye, Lei and Su, Jiangtao and Xu, Zhuoran and
                 Jin, Jian and Chen, Zhengxian and Xu, Shaoqing and
                 Gao, Yulu and Yu, Haibao and Chen, Yuanpei},
  howpublished = {Technical report},
  month        = dec,
  year         = {2026},
  url          = {https://yanglei18.github.io/RoboTouch-Project/assets/RoboTouch.pdf}
}
```

[Contributing](CONTRIBUTING.md) · [Security](SECURITY.md) · [License](LICENSE) · [Notices](THIRD_PARTY_NOTICES.md)
