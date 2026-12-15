<h1 align="center">RoboTouch</h1>

<p align="center">
  <strong>Benchmarking the Robustness of Visuo-Tactile Manipulation<br>
  under Tactile Observation Failures</strong><br>
  Technical report · December 2026
</p>

<p align="center">
  Lei&nbsp;Yang<sup>1</sup>, Ziyang&nbsp;Liu<sup>2</sup>, Ziying&nbsp;Song<sup>1</sup>, Lei&nbsp;Ye<sup>1</sup>, Jiangtao&nbsp;Su<sup>1</sup>, Zhuoran&nbsp;Xu<sup>3</sup>,<br>
  Jian&nbsp;Jin<sup>4</sup>, Zhengxian&nbsp;Chen<sup>2</sup>, Shaoqing&nbsp;Xu<sup>5</sup>, Yulu&nbsp;Gao<sup>6</sup>, Haibao&nbsp;Yu<sup>7</sup>, Yuanpei&nbsp;Chen<sup>3</sup>
</p>

<p align="center">
  <sup>1</sup>Nanyang Technological University &nbsp;·&nbsp; <sup>2</sup>Tsinghua University &nbsp;·&nbsp; <sup>3</sup>PsiBot<br>
  <sup>4</sup>China Academy of Information and Communications Technology &nbsp;·&nbsp; <sup>5</sup>University of Macau<br>
  <sup>6</sup>Beihang University &nbsp;·&nbsp; <sup>7</sup>University of Hong Kong
</p>

<p align="center">
  <a href="https://github.com/yanglei18/RoboTouch">Project home</a> ·
  <a href="docs/benchmark.md#paper-summary">Paper summary</a> ·
  <a href="#quick-start">Quick start</a> ·
  <a href="#connect-a-policy">Your model</a> ·
  <a href="#repository-guide">Guides</a> ·
  <a href="#citation">Citation</a>
</p>

**RoboTouch tests whether a robot can finish a task when its tactile sensors
fail.** For each starting state, it runs the task once with clean feedback
and once for each of [14 tactile faults](docs/benchmark.md#fault-definitions).

Imagine a gripper trying to center itself using the images from its two
fingertips. Both images are clear and arrive on time. What happens if the
controller mistakes left for right?

## Quick start

Try [the gripper example](examples/04_evaluate_policy.py) on Linux or macOS
with Python 3.10+. The toy simulator and controller run on a CPU with no
model weights to download.

```sh
git clone https://github.com/yanglei18/RoboTouch.git
cd RoboTouch
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -e .
python examples/04_evaluate_policy.py
```

The controller moves toward the finger with the dimmer image. Its goal is
to bring the first joint to zero. Compare the two `Executed q[0]` lines in
your terminal.

![Both runs move from 0.375 to 0.250. Clean continues to 0.125 and 0.000. After the C1 swap, the gripper reverses to 0.375 and 0.500.](docs/figures/centering.svg)

Both runs make the same first move. With **Clean** feedback the gripper
continues to the center. In the second run, **C1** swaps the images after
that first move. The same controller reverses direction and hits the limit.

**Why does the failed run say `delivery_valid=True`?** The swap worked as
intended. `task_failure` tells you the gripper missed its goal.

## Evaluate all 15 conditions

To try all 14 faults alongside Clean, run a second CPU example. It uses a
longer synthetic task in which contact moves across the fingertips and
then ends.

```sh
robotouch evaluate --demo --output robotouch-output/contact
```

Open **`robotouch-output/contact/report.html`** in a browser. Use a fresh
output directory if you run it again.

- **Matched** counts starting states with valid outcomes for all 15 runs.
  If it shows `0/1`, check `exclusions` in `summary.json`.
- **Clean** shows the success rate without faults. The colored cells show
  the relative drop from Clean. When Clean is zero, the drop is undefined
  and the [report](docs/result-export.md) shows a dash.

This demo uses just one seed, so each condition has a single outcome.
For a meaningful comparison, [evaluate each policy on the same set of seeds](docs/evaluate-all.md).

## Connect a policy

| What you have | Where to start |
| --- | --- |
| A Python function that predicts actions | Replace `predict()` in [the gripper example](examples/04_evaluate_policy.py). The [adapter guide](docs/policy-adapter.md) explains the input and action shapes. |
| A PyTorch checkpoint | Follow the [PyTorch example](docs/pytorch.md) to load weights, preprocess observations and decode actions. |
| Your own simulator | Wrap its reset, observation and step functions in [a custom task](docs/custom-task.md). Supply clean images so RoboTouch applies each fault once. |
| An existing UniVTAC setup | Use the [insert_hole example](examples/real_task/README.md). You need Isaac Sim, the task files, matching sensor references and your policy. |

## What the paper studies

RoboTouch changes the tactile images just before the policy processes
them. The physical task stays the same. Each action changes the next
contact, so a single misleading image can send the robot down a different
path.

The [technical report](docs/benchmark.md#paper-summary) compares ACT, FTP-1,
N0-TWAM and N0-VTLA across eight tasks, with [coverage varying by model](docs/benchmark.md#policy-interfaces-in-the-report).
The most damaging fault depends on the policy. For example, ACT struggled
most when touch disappeared entirely, while N0-VTLA was most sensitive to
receiving the same frame repeatedly. RoboTouch reports the average drop in
success as well as the worst drop for any one fault or task.

## Repository guide

- **See a fault.** [Step through a synthetic sequence](docs/visualize.md),
  [use your own RGB arrays](docs/data-format.md) or [render a gallery](examples/preview/README.md).
- **Run an evaluation.** Use the [Python API or CLI](docs/local-runs.md),
  [resume an interrupted run](docs/resume.md) or [set up a batch](examples/deployment/README.md).
- **Extend the code.** The [code map](docs/code-map.md) points to the
  [fault operators](src/robotouch/kernel/), [episode loop](src/robotouch/engine.py)
  and [SDK](src/robotouch/sdk/).
- **Work with existing results.** [Recompute metrics from archived counts](examples/reproduction/README.md)
  and [check how the archive differs from the report](docs/benchmark.md#report-and-archive).

## Citation

If you use RoboTouch in your research, please cite the December 2026 technical report.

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
  url          = {https://github.com/yanglei18/RoboTouch}
}
```

[Contributing](CONTRIBUTING.md) · [Security](SECURITY.md) · [License](LICENSE) · [Notices](THIRD_PARTY_NOTICES.md)
