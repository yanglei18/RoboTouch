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
  <a href="docs/fault-atlas.md">Fault Atlas</a>
</p>

<p align="center">
  <a href="#quick-start">CPU quick start</a> &nbsp;·&nbsp;
  <a href="#python-api">Python API</a> &nbsp;·&nbsp;
  <a href="#gpu-setup">GPU setup</a> &nbsp;·&nbsp;
  <a href="#try-a-trained-policy">Run ACT</a> &nbsp;·&nbsp;
  <a href="#evaluate-your-model">Your model</a> &nbsp;·&nbsp;
  <a href="#read-results">Results</a> &nbsp;·&nbsp;
  <a href="#citation">Citation</a>
</p>

**RoboTouch** measures how tactile sensor faults affect manipulation in
closed loop. The benchmark alters only the tactile observations delivered to
the policy. Each action still determines what the robot sees and feels next.

<picture>
  <source media="(prefers-reduced-motion: reduce)" srcset="docs/figures/faults-still.webp">
  <img src="docs/figures/faults.webp" width="100%" alt="Put Bottle in Shelf. The head and wrist cameras and both clean fingertips play above synchronized views of all 14 faults on the right tactile channel.">
</picture>

**One grasp, 14 tactile faults.** Watch the right fingertip as the gripper
releases the bottle. In F6, the markers leave a fading imprint. In T2, a
previous frame stays on screen until the next update.

*Offline replay of one recorded trajectory at half speed. The clock shows
simulation time.*

[Full-speed video · 60 fps](docs/figures/faults.mp4) · [Still frame](docs/figures/faults-still.webp) · [Read the timelines](docs/fault-atlas.md#reading-the-replay)

## How RoboTouch works

1. **Start from the same scene.** For each task and seed, run the policy
   once with clean touch and once for each of [14 faults](docs/fault-atlas.md).
   A fault can remove a sample, distort the image, delay it or send it to
   the wrong finger.
2. **Let the robot react.** RoboTouch changes the tactile input before the
   policy processes it. Cameras, physics and task rules stay intact. Each
   action changes the next contact, so the runs can follow different paths.
3. **Compare outcomes.** The [local report](docs/result-export.md) pairs runs by
   starting state. Read the average loss alongside the worst fault and
   worst task. You can trace each score back to individual episodes.

The [technical report](https://yanglei18.github.io/RoboTouch-Project/assets/RoboTouch.pdf) covers **eight tasks**
and **four policies** across [29 supported policy–task pairs](docs/benchmark.md#task-coverage).
It compares 406 fault conditions with 29 clean baselines.
[See how the same fault affected two insertion tasks](docs/benchmark.md#one-fault-two-outcomes).

<a id="quick-start"></a>

## 1. Install RoboTouch

**For a first look**, follow steps 1–2 on a laptop, then [read the report](#read-results).
**For a trained policy**, clone the repository on your Linux GPU machine
and go straight to [step 3](#gpu-setup). Run commands from the repository root.

```bash
git clone --depth 1 https://github.com/yanglei18/RoboTouch.git
cd RoboTouch
```

For the CPU example, use Python 3.10 or later on Linux or macOS.
These commands use Python 3.12. If your interpreter has a different name,
replace `python3.12` in the first line.

```bash
python3.12 -m venv .venv
source .venv/bin/activate
python -m pip install -e .
```

Already using uv? You can create the same CPU environment with the locked
dependencies using `uv sync --frozen --no-dev --python 3.12`, then run
`source .venv/bin/activate`. If your shell cannot find `robotouch` later,
activate the environment again from the repository root.

## 2. Run your first evaluation on CPU

The [example policy](examples/my_policy.py) tries to balance two fingertip
readings in a synthetic contact task. It needs no simulator or weights.

```bash
robotouch evaluate --model examples/my_policy.py --output robotouch-output/first-run
```

Look for **`synthetic`** and **`matched groups 1/1`**. On a desktop, RoboTouch
opens `robotouch-output/first-run/report.html`. On a server, add `--no-open`
and open the saved file locally. For the next run, choose a new output
folder or omit `--output` to get a fresh one automatically.

<a id="python-api"></a>

### Call RoboTouch from Python

Run the built-in CPU benchmark from a script or notebook. Each call to
`evaluate()` creates a new run. To inspect an existing run, go straight to
[`Results.load()`](#read-results).

```python
from robotouch import Benchmark

results = Benchmark.demo().evaluate()
coverage = results.summary()["coverage"]
print(coverage["included_groups"], "of", coverage["groups"], "matched")
print(results.report_path)  # Open this HTML file in your browser.
```

Bring your own code with [a Python function on CPU](docs/local-runs.md#pass-your-own-prediction-function)
or [a trained policy in the simulator](#evaluate-your-model).

<details>
<summary>Apply one fault to your own fingertip images</summary>

Use `TactileFault` to preview a stream without running a policy. Here C1
swaps the left and right images after the clean first frame.

```python
import numpy as np
from robotouch import TactileFault

left = np.zeros((64, 64, 3), dtype=np.uint8)
right = np.full_like(left, 255)
pair = np.stack([left, right])  # [2, H, W, 3], RGB

swap = TactileFault("C1", fps=60)
first = swap(pair)
second = swap(pair)
print(first.left.mean(), second.left.mean())  # 0.0 255.0
```

Pass one pair per sensor tick in time order. Call `swap.reset()` between
episodes. See [image formats and calibration](docs/data-format.md) for
faults that need a rest image or contact phase.

</details>

<details>
<summary>See a tactile fault change the robot's next move</summary>

```bash
robotouch visualize --fault F7 --output previews/f7.html
```

Open `previews/f7.html` and choose **Next difference** to compare the
clean and delivered images. This [interactive preview](docs/visualize.md)
uses synthetic images. The [fault atlas](docs/fault-atlas.md) shows a
recorded simulation.

```bash
python examples/04_evaluate_policy.py
```

In [this example](examples/04_evaluate_policy.py), the gripper steers toward
the dimmer fingertip. Compare the two `Executed q[0]` lines. Both runs
start with the same move. Then **C1** swaps the two fingertip images and
the gripper reverses direction.

![Clean continues toward zero. After the swap, the first joint reverses direction and reaches 0.500.](docs/figures/centering.svg)

The second run reports both `delivery_valid=True` and `task_failure`.
The sensor swap worked as intended. The gripper missed its goal.

</details>

<a id="gpu-setup"></a>

## 3. Set up a GPU for simulation

Start in a **new Bash shell on Linux** with an assigned NVIDIA GPU.
The simulator uses a separate Python environment. You need the UniVTAC
source, its scene assets and a compatible Isaac Sim installation.

| What you have | How to proceed |
|---|---|
| A working UniVTAC environment | Activate it, set `UNIVTAC_ROOT` and install RoboTouch with `python -m pip install -e .`. |
| Standalone Isaac Sim 4.5 with Isaac Lab, cuRobo and TacEx | Set the four paths in [route B](examples/real_task/README.md#1-set-up-the-simulator-environment), run `bash scripts/setup_isaac.sh`, then `source scripts/activate_isaac.sh`. |
| Neither environment | Follow [the installation guide](examples/real_task/README.md#1-set-up-the-simulator-environment) from the pinned UniVTAC checkout through GPU selection. |

If your scheduler already supplies one full GPU UUID, keep it. Otherwise,
find your assigned card with `nvidia-smi -L` and paste its full `GPU-…` value
at the prompt. Use the same shell for the remaining steps.

```bash
if [[ ! ${CUDA_VISIBLE_DEVICES-} =~ ^GPU-[[:xdigit:]-]{36}$ ]]; then
  nvidia-smi -L
  read -r -p "Assigned GPU UUID: " CUDA_VISIBLE_DEVICES
  export CUDA_VISIBLE_DEVICES
fi
python -m robotouch.cli --help
```

Look for `evaluate` in the command list. Step 4 runs the simulator.

<a id="try-a-trained-policy"></a>

## 4. Run ACT on Insert Hole

Try a trained policy before connecting your own. This command prepares the
included task files, downloads and verifies the official ACT weights
(about 548 MB), and runs **one starting state × 15 conditions**.

```bash
python scripts/run_act.py --task insert_hole --no-open --output robotouch-output/act-first
```

`ACT ready` means the inputs passed validation. The simulator then reports
each completed condition from `[1/15]` to `[15/15]`. The first time estimate
includes simulator startup and can be high. Look for
`frozen_local` and `matched groups 1/1` in the final summary. Open
`robotouch-output/act-first/report.html` to see which insertions succeeded.
If you see `Partial report`, [check the first error](examples/real_task/README.md#troubleshooting)
even if the shell returned zero.

- **Prepare only** with `python scripts/run_act.py --task insert_hole --prepare-only`.
- **[Record a replay](docs/replay.md)** with `python scripts/run_act.py --task insert_hole --record`.
  Install Pillow with `pip install -e '.[preview]'` first. Open the replay from `report.html`.
- **No Hugging Face access on the GPU host?** [Copy three verified files](examples/real_task/README.md#offline-act)
  and add `--weights ../ACT` to the command above.
- **Run the full task** by adding `--full` and choosing a new output folder
  for 100 starting states (1,500 episodes).

[Other ACT tasks](examples/real_task/README.md#check-one-seed-with-the-released-act-model) · [FTP-1 and N0-TWAM](examples/real_task/other_models.md)

<a id="evaluate-your-model"></a>

## 5. Connect your own policy in one file

**RoboTouch calls `predict(obs)` on your `MyPolicy` instance whenever it needs a new action plan.**
You load the checkpoint and translate between your model and the simulator.
RoboTouch resets the scene, applies each fault, executes the actions and
writes the report.

After [GPU setup](#gpu-setup), prepare Insert Hole once if you skipped ACT.

```bash
python scripts/prepare_assets.py --task insert_hole
```

Save this adapter as **`my_policy.py`** in the repository root. Place your
`policy.pt` beside it.
Replace `my_training.load_model` and `self.model.predict` with your own
loader and inference call. This example assumes your predictor accepts
missing fingertip images and returns joint targets in simulator units.

```python
from pathlib import Path

import numpy as np
from my_training import load_model  # Your inference package

TASK = "insert_hole"
CHECKPOINT = Path(__file__).with_name("policy.pt")
SUPPORTS_MISSING_TOUCH = True  # Only if the predictor handles None


class MyPolicy:
    def __init__(self):
        self.model = load_model(CHECKPOINT)

    def predict(self, obs):
        targets = self.model.predict(
            head=obs.vision["top"],
            wrist=obs.vision["wrist_l"],
            left=obs.sensor("left").payload,
            right=obs.sensor("right").payload,
            qpos=obs.proprio,
        )
        return np.asarray(targets, dtype=np.float32)
```

| What crosses the interface | What your adapter should do |
|---|---|
| `MyPolicy()` | RoboTouch creates a fresh instance for each episode. It hashes `CHECKPOINT` for the report. Load the weights in your code. |
| Head and wrist cameras | Read RGB `uint8` images in `[H, W, 3]` order. Apply your training transforms. The CPU demo has no cameras. |
| Left and right touch | Each image is an RGB `uint8` array of shape `[H, W, 3]`. A1 and A2 can deliver `None`. Use your policy's missing-input behavior. The fault has already been applied. |
| State and action | Read `obs.proprio`. Return absolute positions for seven arm joints and the gripper as a floating NumPy array. Use `[8]` for one step or `[H, 8]` for H steps at 120 Hz. |

For a PyTorch output, undo action normalization, remove any batch dimension
and call `targets.detach().cpu().numpy()` before returning it.
The [PyTorch template](examples/real_task/README.md#connect-a-pytorch-checkpoint)
also covers loading a state dictionary.

**Start with one seed.** From the repository root, run the command below.
Use only a trusted adapter because Python executes its contents.

```bash
robotouch evaluate --model my_policy.py --first-group --output robotouch-output/my-first
```

Expect **15 episodes** and check **`matched groups 1/1`** in
`robotouch-output/my-first/report.html`. Add `--no-open` on a headless
server. For a [recorded replay](docs/replay.md), install the preview
dependencies and add `--record` to the first-group command.

**Run the full task** in a fresh directory with the same adapter.
The default protocol selects 100 seeds × (Clean + 14 faults) = 1,500 episodes.

```bash
robotouch evaluate --model my_policy.py
```

[Run from Python](docs/local-runs.md#run-a-prepared-task-from-python) · [Add policy state](docs/policy-adapter.md#connect-a-model) · [Use another simulator or action space](docs/custom-task.md)

<a id="read-results"></a>

## 6. Read and share the report

Use the folder printed by your run. The commands below use the CPU example.
For ACT, replace `robotouch-output/first-run` with `robotouch-output/act-first`
in both commands. Reading and exporting results starts no new episodes.

```bash
robotouch report --input robotouch-output/first-run
```

1. **Matched** tells you how many starting states have valid outcomes for
   all 15 conditions. A failed grasp can still count. For `0/1`, check
   **Episode diagnostics** and `exclusions` in `summary.json`.
2. Compare **Clean success** with **Faulty success**, then find the
   **Worst fault**. One starting state gives just one outcome per condition.
3. Open `per_seed.csv` to trace an outcome to its starting state and fault.

To make a shareable copy, choose a new destination and run this in the
environment where you installed RoboTouch.

```bash
python - <<'PY'
from robotouch import Results

run = Results.load("robotouch-output/first-run")
print(run.summary()["coverage"])
print(run.replay_path)  # None for a run without a recording
run.export("robotouch-output/shared-report")
PY
```

The new folder contains `report.html`, `summary.json`, `config.json` and
three CSV tables by task, fault and seed. Recordings and checkpoints stay
in the original run directory. To share a [replay](docs/replay.md), include
the complete original run folder.

## Repository guide

- [Documentation index](docs/README.md) · [CLI and Python](docs/local-runs.md) · [Report fields](docs/result-export.md)
- [Fault mechanisms](docs/fault-models.md) · [Sensor timing](docs/noise-baseline.md) · [Recorded examples](docs/fault-atlas.md)
- [Code map](docs/code-map.md) · [Custom tasks](docs/custom-task.md) · [Batch deployment](examples/deployment/README.md)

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
