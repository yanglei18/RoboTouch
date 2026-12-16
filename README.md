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

**RoboTouch loads one adapter file.** Your model can live in its own
repository. The adapter imports the model, loads its weights and passes
the robot's observations to it. RoboTouch runs the simulation, injects
the faults and scores the actions.

- [Run a complete PyTorch example on CPU](#quick-start) with the code and weights recipe in this repository.
- [Connect your trained policy to UniVTAC](#your-trained-policy) if you already have a checkpoint.
- [Run the official ACT checkpoint](#try-a-trained-policy) if you want a trained example on a GPU.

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

The command above loads [`robotouch_policy.py`](examples/new_model/robotouch_policy.py).
Here is the connection between the evaluator and the installed model.

```python
from pathlib import Path
from tiny_touch.inference import load_policy

TASK = "demo_contact"
MODEL_ID = "tiny-touch"
CHECKPOINT = Path(__file__).resolve().with_name("policy.pt")
SUPPORTS_MISSING_TOUCH = True


class MyPolicy:
    def __init__(self):
        self.model = load_policy(CHECKPOINT)

    def predict(self, obs):
        return self.model.predict(
            left=obs.sensor("left").payload,
            right=obs.sensor("right").payload,
            qpos=obs.proprio,
        )
```

1. **Once per episode**, RoboTouch creates `MyPolicy()`. [`load_policy`](examples/new_model/tiny_touch/inference.py)
   builds the network, loads the PyTorch state dictionary and calls `eval()`.
2. **At each policy query**, RoboTouch calls `predict(obs)` with the delivered
   tactile images. The model computes the next joint targets. When a finger
   is missing, this controller holds its current position.
3. **After each action**, the simulator updates the contact. RoboTouch collects
   the next observation and repeats until the episode ends.

<a id="your-trained-policy"></a>
<a id="gpu-setup"></a>

### Connect your trained policy to UniVTAC

For **Insert Hole**, start in a fresh Linux shell with the
[UniVTAC and Isaac Sim environment](examples/real_task/README.md#1-set-up-the-simulator-environment)
active. Run the commands from the RoboTouch checkout. Use your own
model directory in place of `../my_model`.

```bash
# Install the benchmark and your model package in the same environment.
python -m pip install -e .
python -m pip install -e ../my_model

# Prepare Insert Hole and put the adapter next to your inference code.
python scripts/prepare_assets.py --task insert_hole
cp -n examples/real_task/new_policy.py ../my_model/robotouch_policy.py
```

The second install command assumes your project has a `pyproject.toml`
or `setup.py`. For a [plain Python project](examples/real_task/README.md#install-your-model),
install its dependencies and keep its inference module beside the adapter.

**Edit only [`robotouch_policy.py`](examples/real_task/new_policy.py)** in your
model folder. The numbers in the file show where to make each change.

| Where | What to supply |
|---|---|
| 1. `__init__` | Your real import, checkpoint path and loader. Set `TASK` and `MODEL_ID`. |
| 2. `predict` | Your inference call with [head, wrist, left touch, right touch and joint positions](examples/real_task/README.md#write-your-entry-point). Keep your usual transforms. A1 and A2 can deliver `None` for a fingertip. |
| 3. `return` | Absolute targets in simulator units for seven arm joints and the gripper. Return a floating NumPy array of shape `[8]` or `[H, 8]` for H steps at 120 Hz. |

For example, if your installed model accepts five named inputs and returns
absolute NumPy joint targets, the call in `MyPolicy` looks like this.

```python
def predict(self, obs):
    return self.model.predict(
        head=obs.vision["top"],
        wrist=obs.vision["wrist_l"],
        left=obs.sensor("left").payload,
        right=obs.sensor("right").payload,
        qpos=obs.proprio,
    )
```

Match the argument names to your predictor. The two tactile inputs
already include the selected fault. Pass them through your usual
preprocessing exactly once.

[PyTorch checkpoint without a loader](examples/real_task/README.md#connect-a-pytorch-checkpoint) · [Action chunks](examples/real_task/README.md#example-with-a-model-that-predicts-16-steps) · [Other action spaces](examples/real_task/README.md#does-my-policy-fit)

**Run one seed.** This evaluates Clean and all 14 faults on the same starting state.

```bash
robotouch evaluate --model ../my_model/robotouch_policy.py --first-group --output robotouch-output/my-first
```

Open `robotouch-output/my-first/report.html`. Check [model calls and fault
delivery](examples/real_task/README.md#read-your-results) before interpreting
task success. Use `--no-open` on a server. Add [`--record`](docs/guides/replay.md)
to a fresh run for frame-by-frame replay.

**Run all 100 seeds.** The command starts a fresh evaluation of 1,500
episodes and writes a new report.

```bash
robotouch evaluate --model ../my_model/robotouch_policy.py
```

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
