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

## Evaluate your own model

**Add one adapter file to your model’s repository.** Your model reads
camera images, fingertip images and joint state, then returns the next actions.
RoboTouch runs the simulator, applies the faults and writes the report.
You can leave the benchmark code, seeds and fault settings untouched.

[Try the CPU demo](#quick-start) · [Run the released ACT model](#try-a-trained-policy) · [Read a report](#read-results)

<a id="get-the-code"></a>

### 1. Get the code

```bash
git clone --depth 1 https://github.com/yanglei18/RoboTouch.git
cd RoboTouch
```

<a id="gpu-setup"></a>

For this example, your policy should be trained for **Insert Hole** and
predict absolute joint positions at **120 Hz**. Use the [Linux GPU setup](examples/real_task/README.md#1-set-up-the-simulator-environment)
to prepare UniVTAC and Isaac Sim. Install your model's dependencies in the
same environment. If your policy uses [another action space or clock](examples/real_task/README.md#does-my-policy-fit),
check the interface before you run it.

### 2. Connect your predictor

Suppose your model lives in `../my_model/` with its own inference code and
weights. Replace that path with your directory. If you have a raw PyTorch
`state_dict`, use the [checkpoint loader](examples/real_task/README.md#connect-a-pytorch-checkpoint).
For an existing predictor, prepare the task once and copy the
[adapter template](examples/real_task/new_policy.py) from the RoboTouch checkout.

```bash
python scripts/prepare_assets.py --task insert_hole
cp -n examples/real_task/new_policy.py ../my_model/robotouch_policy.py
```

**Edit only `robotouch_policy.py`.** The three numbers in the file correspond
to these steps.

| Where | What to change |
|---|---|
| **1. Load** | Set `TASK`, `MODEL_ID` and `CHECKPOINT`. In `__init__`, call your own loader. The template expects your `inference.py` to provide `load_policy(path)`. |
| **2. Predict** | In `predict(obs)`, map the two cameras, two fingertips and robot state to your inference call. Keep your usual preprocessing and missing-input handling. |
| **3. Decode** | Return a floating NumPy array of absolute targets for seven arm joints and the gripper. Use `[8]` for one action or `[H, 8]` for H actions before replanning. |

Here is the part that connects RoboTouch to your model. Change the argument
names and the call to match your predictor.

```python
def predict(self, obs):
    targets = self.model.predict(
        head=obs.vision["top"],
        wrist=obs.vision["wrist_l"],
        left=obs.sensor("left").payload,
        right=obs.sensor("right").payload,
        qpos=obs.proprio,
    )
    return np.asarray(targets)  # Already in simulator units in this example
```

Touch arrives **after** fault injection. A missing fingertip arrives as
`None`. Keep `SUPPORTS_MISSING_TOUCH = True` only if your adapter handles it.
[Input shapes and action order](examples/real_task/README.md#write-your-entry-point) · [Decode an action chunk](examples/real_task/README.md#example-with-a-model-that-predicts-16-steps)

### 3. Run a robustness evaluation

Start with one seed. This runs 15 episodes and opens the HTML report on a desktop.

```bash
robotouch evaluate --model ../my_model/robotouch_policy.py --first-group --output robotouch-output/my-first
```

Open `robotouch-output/my-first/report.html`. **Matched 1/1** means all 15
outcomes can be compared. [Check the first seed](examples/real_task/README.md#read-your-results)
for model calls, valid fault delivery and plausible actions. Add `--no-open` on a server or
[`--record`](docs/guides/replay.md) to save a replay.

**Full evaluation** · Run the same adapter on 100 seeds × 15 conditions.
This creates a fresh report and includes the first seed again.

```bash
robotouch evaluate --model ../my_model/robotouch_policy.py
```

<a id="try-a-trained-policy"></a>

<details>
<summary><strong>Need a trained example? Run ACT on Insert Hole</strong></summary>

After [GPU setup](#gpu-setup), run the following command. The script prepares
the task and downloads the official weights (about 548 MB) on first use.

```bash
python scripts/run_act.py --task insert_hole --output robotouch-output/act-first
```

`ACT ready` means the inputs are ready. Wait for `[15/15]` and check the
matched count in `robotouch-output/act-first/report.html`.
[Offline setup](examples/real_task/README.md#offline-act) · [Other tasks](examples/real_task/README.md#check-one-seed-with-the-released-act-model) · [FTP-1 and N0-TWAM](examples/real_task/other_models.md)

</details>

<a id="quick-start"></a>

## Run your first evaluation on CPU

From the [RoboTouch checkout](#get-the-code), run the synthetic example
on Linux or macOS with Python 3.10 or later. No weights or simulator required.

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -e .
robotouch evaluate --model examples/my_policy.py --output robotouch-output/first-run
```

The [example controller](examples/my_policy.py) tries to balance the readings
between two fingertips in a synthetic task. It moves toward the dimmer
finger. What happens when the sensor labels are swapped?

Look for **`matched groups 1/1`** and open `robotouch-output/first-run/report.html`
if your browser did not open automatically. For another run, choose a fresh
output directory. [Follow the two trajectories](docs/README.md)
to see why the same controller can move in opposite directions.

<a id="python-api"></a>

**Prefer Python?** From an installed environment, this runs the built-in
CPU example and prints the location of a fresh report.

```python
from robotouch import Benchmark

run = Benchmark.demo().evaluate()
print(run.report_path)
```

[Pass a prediction function](docs/guides/README.md#pass-your-own-prediction-function) · [Apply a fault to RGB images](docs/faults/images.md) · [Load a saved report](#read-results)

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

Read your first saved report in Python without running the policy again.
For the CPU demo, use `robotouch-output/first-run` instead.

```python
from robotouch import Results

run = Results.load("robotouch-output/my-first")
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
