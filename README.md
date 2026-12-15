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
  <a href="#evaluate-your-model">Evaluate your model</a> &nbsp;·&nbsp;
  <a href="#try-a-trained-policy">Run ACT</a> &nbsp;·&nbsp;
  <a href="#quick-start">CPU quick start</a> &nbsp;·&nbsp;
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

## Evaluate your model

**Can your robot still insert a part when a fingertip image freezes?**

1. **Write one file.** In `my_policy.py`, set `TASK = "insert_hole"` and
   define `MyPolicy.predict(self, obs)`. Read the cameras, fingertip images
   and joint positions. Return the next action or a sequence of actions.
2. **Run one command** after [setting up the simulator](examples/real_task/README.md#prepare-the-inputs)
   and preparing the included inputs once with `python scripts/prepare_assets.py --all`.

   ```sh
   robotouch evaluate --model my_policy.py
   ```

3. **Read the report.** On a desktop, `report.html` opens automatically.
   The command also prints a link. Compare Clean
   success with each fault and see which one costs your model the most.

The command runs one task from **100 starting states × 15 conditions**.
The [UniVTAC guide](examples/real_task/README.md) covers all eight task
names, 120 Hz joint targets and [PyTorch weights](examples/real_task/README.md#connect-a-pytorch-checkpoint).

### Try a trained policy

With [UniVTAC and Isaac Sim set up](examples/real_task/README.md#prepare-the-inputs),
try **ACT on Insert Hole** before writing your own policy.

```bash
python scripts/run_act.py --task insert_hole
```

This uses the [included task bundle](docs/external-assets.md#task-files-for-local-evaluation),
downloads the matching weights and evaluates **one starting state under all
15 conditions**. Add `--prepare-only` to stop before simulation or `--full`
to run all 100 starting states.

[Eight ACT tasks and offline setup](examples/real_task/README.md#check-one-seed-with-the-released-act-model) · [FTP-1 and N0-TWAM adapters](examples/real_task/other_models.md)

## Quick start

Run a small closed-loop evaluation on **CPU** with Python 3.10+ on Linux
or macOS. The example includes a synthetic contact task and a controller.
You can run it without downloading weights or installing Isaac Sim.

```sh
git clone https://github.com/yanglei18/RoboTouch.git
cd RoboTouch
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -e .
robotouch evaluate --model examples/my_policy.py
```

The **`report.html`** page opens automatically on a desktop.
Use `--no-open` to save it without opening a browser. Look for
**Matched** first. A count of `1/1` means the starting state has a valid
outcome for Clean and every fault. For `0/1`, check `exclusions` in
`summary.json`. With one seed, each condition has just one outcome.
Change `predict` in [the example](examples/my_policy.py) to try your own rule.
Each run writes a fresh folder under `robotouch-output/`.

If you use uv, `uv sync --frozen --no-dev --python 3.10` installs the locked
CPU dependencies in `.venv` instead of the pip steps above. Keep the
[Isaac Sim environment](examples/real_task/README.md#1-set-up-the-simulator-environment) separate.

### See what the policy receives

```sh
robotouch visualize --fault F7 --output previews/f7.html
```

Open **`previews/f7.html`** and choose **Next difference**. Compare the
clean and delivered images during contact. This [interactive preview](docs/visualize.md)
uses synthetic images. The [fault atlas](docs/fault-atlas.md) shows the same
mechanisms on a recorded simulation.

### Follow one decision

```sh
python examples/04_evaluate_policy.py
```

In [this example](examples/04_evaluate_policy.py), a gripper steers toward the
dimmer fingertip to center its first joint. Compare the two `Executed q[0]`
lines. Both runs start with the same move. Then **C1** swaps the two
fingertip images and the gripper reverses direction.

![The first joint moves from 0.375 to 0.250 in both runs. Clean continues to 0.125 and 0.000. After the swap it returns to 0.375 and reaches 0.500.](docs/figures/centering.svg)

The second run reports both `delivery_valid=True` and `task_failure`.
The swap worked as intended. The gripper missed its goal.

## Repository guide

- **Understand the method** · [Fault definitions](docs/benchmark.md#fault-definitions) · [Sensor timing](docs/noise-baseline.md) · [Model interfaces](docs/benchmark.md#policy-interfaces-in-the-report)
- **Work with images** · [Use your own RGB arrays](docs/data-format.md) · [Render a video gallery](examples/preview/README.md)
- **Run experiments** · [CLI and Python](docs/local-runs.md) · [Resume a run](docs/resume.md) · [Batch deployment](examples/deployment/README.md)
- **Adapt a policy** · [Python interface](docs/policy-adapter.md) · [PyTorch weights and state](docs/pytorch.md) · [Custom environments](docs/custom-task.md) · [All 15 conditions](docs/evaluate-all.md)
- **Extend RoboTouch** · [Code map](docs/code-map.md) · [Fault operators](src/robotouch/kernel/) · [Episode loop](src/robotouch/engine.py) · [SDK](src/robotouch/sdk/)
- **Read previous results** · [Recompute archived metrics](examples/reproduction/README.md) · [How the archive differs from the report](docs/benchmark.md#report-and-archive)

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
