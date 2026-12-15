# RobTouch

**RoboTouch: Benchmarking the Robustness of Visuo-Tactile Manipulation under Tactile Observation Failures**

December 2026 technical report · Developer preview

[Quick start](#quick-start) · [Visualize all 14 faults](#visualize-all-14-faults) · [Connect a policy](#connect-a-policy) · [Method guide](docs/benchmark.md)

A robot grasps a bottle. Both fingertip images look plausible, but the left
image comes from the right finger. Would the policy still hold the bottle?

RobTouch lets you introduce failures like this into the tactile stream of a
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

Use Python 3.10+ on Linux or macOS. The package retains its original
`robotactile` import path. This example needs only the base installation.

```sh
git clone https://github.com/yanglei18/RobTouch.git
cd RobTouch
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -e .
```

**Swap the two fingertips for one frame.** Paste this into Python in the
activated environment. The example uses a bundled synthetic episode and
the C1 operator. The window `[4, 5)` affects only frame 4.

```python
from robotactile.api import FaultManifest, Observability, apply_fault
from robotactile.kernel.fixtures import make_synthetic_episode

swap = FaultManifest(
    operator_id="C1_sensor_identity_misrouting",
    severity_level=5,
    operator_seed=17,
    start_index=4,
    stop_index=5,
    sensor_slots=("left", "right"),
    observability=Observability.BLIND,
    parameters={},
)

trace = apply_fault(make_synthetic_episode(), swap)
for i in (3, 4, 5):
    frame = trace.delivered_records[i]
    print(i, frame.provenance_for("left").physical_source_id)
```

The expected sources for the **left** slot are `3 left`, `4 right`, `5 left`.
The evaluator can trace each sample to its source. The policy sees the image
in the usual left slot and receives no fault label.

## Visualize all 14 faults

Install FFmpeg on your system, then run these commands in the same environment.

```sh
python -m pip install -e '.[preview]'
python examples/preview/render_dynamic_noise.py --output ../robtouch-gallery
```

Open **`../robtouch-gallery/index.html`**. Watch F6 after the object loses
contact, then compare the two fingers under T3. The [gallery guide](examples/preview/README.md)
shows how to supply your own RGB sequence.

The gallery uses the `v5-response-v2` template at 60 Hz, S5, with onset at
index 1. The one-frame example above uses a shorter teaching window. Both
examples run offline without model weights, Isaac Sim or a GPU.

## Connect a policy

```mermaid
flowchart LR
    S[Simulator] -->|Fingertip RGB| F[Clean or one fault]
    F --> P[Policy preprocessing]
    S -->|Cameras and robot state| P
    P --> M[Policy]
    M -->|Actions change the next contact| S
```

1. **Choose an adapter.** Inspect the configuration for an existing policy
   or [implement your own](docs/development.md#add-a-policy-in-your-own-python-process).

   ```python
   from robotactile.api import native_config_schema

   print(native_config_schema("act"))
   ```

2. **Connect the simulator.** Return clean observations from the backend.
   The [episode engine](docs/development.md#run-one-closed-loop-episode)
   applies the selected fault before inference. Keep the tactile clock
   independent of how often the policy predicts actions.
3. **Evaluate matched episodes.** Pair Clean with one episode for each
   of the 14 faults at the same initial seed. Use the
   [frozen protocol](docs/noise-baseline.md) for task-specific timing and
   calibration, then [score your own counts](docs/snapshot-metrics.md#use-the-python-api-with-your-own-counts).

A full simulation requires [external assets and runtimes](docs/external-assets.md).
See [deployment](docs/reproducible-deployment.md) and [monitoring](docs/monitoring.md)
for batch evaluation.

[Code map](docs/code-map.md) · [Historical data and reproduction limits](docs/benchmark.md#report-and-archive) · [Contributing](CONTRIBUTING.md) · [Security](SECURITY.md) · [License](LICENSE) · [Notices](THIRD_PARTY_NOTICES.md)
