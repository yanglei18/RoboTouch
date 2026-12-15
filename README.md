# RoboTouch

**RoboTouch: Benchmarking the Robustness of Visuo-Tactile Manipulation under Tactile Observation Failures**

December 2026 technical report · Developer preview

[Quick start](#quick-start) · [CLI and Python](docs/local-runs.md) · [Custom task](docs/custom-task.md) · [PyTorch](docs/pytorch.md) · [UniVTAC example](examples/real_task/README.md) · [Method](docs/benchmark.md)

A robot grasps a bottle. Both fingertip images look plausible, but the left
image comes from the right finger. Would the policy still hold the bottle?

RoboTouch lets you introduce failures like this into the tactile stream of a
manipulation policy. You can inspect a single observation on a CPU, replay
a sequence, or study how a policy responds in closed-loop simulation.

## What the paper contributes

1. **A taxonomy of tactile failures.** Drawing on documented failures of
   vision-based tactile sensors, RoboTouch defines 14 faults across four
   properties of a tactile observation.
2. **A closed-loop benchmark.** Each fault acts on raw fingertip images
   before policy preprocessing, using only current and past samples.
   Clean and faulty episodes start from the same task and seed. The benchmark
   measures both average degradation and the worst drop across faults and tasks.
3. **A study across four policies.** The report examines ACT, FTP-1, N0-TWAM
   and N0-VTLA. It finds that unreliable touch can lose its benefit,
   different faults matter most for different policies, and degradation
   can concentrate in a few tasks.

| Dimension | Question | Faults |
| --- | --- | --- |
| Observation Availability | Did the sample arrive? | A1 Stream Absence · A2 Frame Erasure |
| Signal Fidelity | Does it represent the contact? | F1 Global Response Drift · F2 Spatial Sensitivity Attenuation · F3 Persistent Surface Artifact · F4 Local Nonresponsive Patch · F5 Contact Shape Distortion · F6 Residual Imprint · F7 High-Load Saturation |
| Temporal Integrity | Is it timely? | T1 Fixed Latency · T2 Sample and Hold · T3 Cross-Sensor Skew |
| Contextual Consistency | Does it belong here? | C1 Sensor Identity Swap · C2 Frame Misregistration |

## Quick start

Use Python 3.10+ on Linux or macOS. The CPU demos need no simulator download,
weights or FFmpeg. Only example 05 requires PyTorch.

```sh
git clone https://github.com/yanglei18/RoboTouch.git
cd RoboTouch
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -e .
robotouch evaluate --demo --output robotouch-output/contact
robotouch report --input robotouch-output/contact
```

Open `robotouch-output/contact/report.html`. The CPU example runs one
synthetic contact task under Clean and 14 faults. Check the matched group
count before reading the scores. Use a new output directory for another run.

To see what a fault does to the two tactile images, pick a code and open
the [offline preview](docs/visualize.md) in a browser.

```sh
robotouch list-faults
robotouch visualize --fault F4 --output previews/f4.html
```

**Swap two fingertips.** Feed the operator one RGB pair at each tactile
tick. The first pair establishes the clean reference. C1 swaps the
destinations from the next frame onward.

```python
import numpy as np
from robotouch import TactileFault

pair = np.zeros((2, 32, 32, 3), dtype=np.uint8)
pair[0, :, :, 0] = 255  # Red left fingertip
pair[1, :, :, 2] = 255  # Blue right fingertip

swap = TactileFault("C1", fps=60)
print(swap(pair).left[0, 0])  # Frame 0, red
print(swap(pair).left[0, 0])  # Frame 1, blue
swap.reset()                  # Start a new episode
```

Use `.rgb` for the delivered pair and `.source_indices` to inspect timing.
Missing samples stay explicit. The [array guide](docs/data-format.md)
lists the operators that need contact phases, rest images or calibration.

| Try it | What you learn |
| --- | --- |
| `python examples/01_apply_fault.py` | Follow both images through a sensor swap. |
| `python examples/02_dynamic_sequence.py` | Track an imprint after contact ends at 120 Hz. |
| `python examples/03_closed_loop.py` | Watch actions change the next robot state in a toy loop. |
| `python examples/04_evaluate_policy.py` | See a fingertip swap reverse a decision, then [plug in your own policy](docs/policy-adapter.md). |
| `python examples/05_pytorch_policy.py` | [Wrap a PyTorch module](docs/pytorch.md) and decode an action or action chunk. |
| `python examples/06_evaluate_all.py --output ../contact-demo` | Run Clean and all 14 faults on a synthetic contact and [read the report](docs/result-export.md). |
| `python examples/07_custom_task.py --output-dir robotouch-output/custom` | [Connect a NumPy policy and a simulator](docs/custom-task.md) using the same local runner. |

## Evaluate all 15 conditions

From Python, the same CPU example returns a handle to the saved results.

```python
import robotouch as rt

results = rt.Benchmark.demo().evaluate()
print(results.summary()["coverage"])
print(results.report_path)
```

To try a PyTorch model on CPU, install the optional dependency.

```sh
python -m pip install -e '.[torch]'
python examples/05_pytorch_policy.py --all-conditions ../torch-demo
```

Open `../torch-demo/report.html` for a task-by-fault heatmap and episode
diagnostics. The same directory contains the run settings, per-seed rows
and [CSV and JSON summaries](docs/result-export.md). Use a new directory
for each run. Both demos use synthetic observations and one seed.

For a real task, start with the [UniVTAC insert_hole example](examples/real_task/README.md).
It requires your simulator, task files and model. For an existing project,
expose a [benchmark factory](docs/local-runs.md#use-your-own-model) or
[reuse a list of task bindings](docs/evaluate-all.md).

```sh
robotouch evaluate --factory my_project.job:build_benchmark --output ../my-run
```

RoboTouch reads each task's approved timing, seeds and condition order.
Only complete matched groups contribute to local scores. The local runner
never submits jobs or changes the experiment ledger. For long runs, enable
[condition-level checkpoints](docs/resume.md) on the first invocation.

## Visualize all 14 faults

Install FFmpeg on your system, then run these commands in the same environment.

```sh
python -m pip install -e '.[preview]'
python examples/preview/render_dynamic_noise.py --output ../robotouch-gallery
```

Open **`../robotouch-gallery/index.html`**. Watch F6 after the object loses
contact, then compare the two fingers under T3. The [gallery guide](examples/preview/README.md)
shows how to supply your own RGB sequence.

The gallery and Python API use the [default RoboTouch protocol](docs/noise-baseline.md)
automatically. Frame zero stays clean and the fault window opens at frame one.
The gallery uses a 60 Hz synthetic source. Examples 03 and 04 use short
teaching windows. Use the task's frozen configuration for formal evaluations.

## Connect a policy

Start with [example 04](examples/04_evaluate_policy.py). A toy gripper moves
toward the center under Clean and reaches the boundary under C1. Both deliveries
pass validation. Copy the file and replace `make_policy()` to load your model.
The [integration guide](docs/policy-adapter.md) walks through input transforms,
action chunks, reset handling and the switch to your own simulator.

```mermaid
flowchart LR
    S[Simulator] -->|Fingertip RGB| F[Clean or one fault]
    F --> P[Policy preprocessing]
    S -->|Cameras and robot state| P
    P --> M[Policy]
    M -->|Actions change the next contact| S
```

1. **Choose an adapter.** Use `from robotouch import api` and
   `api.native_config_schema("act")` to inspect an existing interface,
   or [implement your own](docs/policy-adapter.md).
2. **Connect the simulator.** Return clean observations from the backend.
   The [episode engine](docs/development.md#run-one-closed-loop-episode)
   applies the selected fault before inference. Keep the tactile clock
   independent of how often the policy predicts actions.
3. **Evaluate matched episodes.** Use `robotouch.evaluate_pair` for a
   local comparison of Clean and one fault. Use
   [`robotouch.evaluate_all`](docs/evaluate-all.md) for one Clean episode
   and all 14 faults at each seed under the [frozen protocol](docs/noise-baseline.md).
   If you already have paired counts, [score them directly](docs/snapshot-metrics.md#use-the-python-api-with-your-own-counts).

A full simulation requires [external assets and runtimes](docs/external-assets.md).
See [deployment](docs/reproducible-deployment.md) and [monitoring](docs/monitoring.md)
for batch evaluation.

Use `robotouch` for Python imports and run `robotouch --help` for CLI commands.
The [code map](docs/code-map.md) covers migration from older imports and commands.

[Historical data and reproduction limits](docs/benchmark.md#report-and-archive) · [Contributing](CONTRIBUTING.md) · [Security](SECURITY.md) · [License](LICENSE) · [Notices](THIRD_PARTY_NOTICES.md)
