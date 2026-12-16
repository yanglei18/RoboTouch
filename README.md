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

## Start here

- **Trying RoboTouch for the first time?** [Run the CPU example](#quick-start) and open the report. No weights or GPU required.
- **Have a trained policy?** [Connect your model](#evaluate-your-model) and run one seed in simulation. You can skip the CPU example and ACT.
- **Already have results?** [Read the report](#read-results) or [compare recorded episodes](docs/guides/replay.md).

<a id="quick-start"></a>

## Run your first evaluation on CPU

On Linux or macOS, use Python 3.10 or later. Run these commands in a terminal.

```bash
git clone --depth 1 https://github.com/yanglei18/RoboTouch.git
cd RoboTouch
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

<a id="evaluate-your-model"></a>

## Evaluate your own model

<a id="gpu-setup"></a>

**Prepare the simulator once.** This example uses Insert Hole on a Linux GPU
machine with UniVTAC and Isaac Sim. If you skipped the CPU example, run
just the [clone and `cd` commands](#quick-start). Follow the
[GPU setup guide](examples/real_task/README.md#1-set-up-the-simulator-environment)
to install RoboTouch in the simulator environment and select a GPU.
From the repository root, prepare the task files.

```bash
python scripts/prepare_assets.py --task insert_hole
```

**Write one adapter.** Save `my_policy.py` beside `policy.pt` in the repository
root. Replace the `my_training` import and the model call with your own
inference code. RoboTouch creates a fresh `MyPolicy` for each episode
and calls `predict(obs)` whenever the simulator needs a new action plan.

```python
from pathlib import Path

import numpy as np
from my_training import load_model  # Your own loader

TASK = "insert_hole"
CHECKPOINT = Path(__file__).with_name("policy.pt")
SUPPORTS_MISSING_TOUCH = True  # Set this only if your model handles None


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

| Input or output | What your code receives or returns |
|---|---|
| Cameras and touch | RGB `uint8` images in `[H, W, 3]` order. Apply your training transforms. A1 and A2 can deliver `None` for a fingertip. |
| Joint state | `obs.proprio` holds the current joint positions. |
| Next action | Return absolute targets for seven arm joints and the gripper in simulator units. Use `[8]` for one step or `[H, 8]` for H steps at 120 Hz. |

RoboTouch applies the fault before `predict`. Keep your usual missing-input
handling and undo action normalization before returning targets. If you have
a PyTorch state dictionary, [use the checkpoint template](examples/real_task/README.md#connect-a-pytorch-checkpoint).

**Run one starting state.** This command evaluates Clean and all 14 faults.

```bash
robotouch evaluate --model my_policy.py --first-group --output robotouch-output/my-first
```

Check `robotouch-output/my-first/report.html` for **Matched 1/1**.
Add `--no-open` on a headless machine. To save a [frame-by-frame replay](docs/guides/replay.md),
install the recording dependencies and add `--record` to a fresh run.

**Ready for all 100 starting states?** This starts a new evaluation of
1,500 episodes in its own output directory.

```bash
robotouch evaluate --model my_policy.py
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

Read the CPU example's saved results without running the policy again.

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
