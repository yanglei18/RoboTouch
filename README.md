# RobTouch

**RoboTouch: Benchmarking the Robustness of Visuo-Tactile Manipulation under Tactile Observation Failures**  
Code and archived simulation results for the December 2026 technical report · Developer preview

[Method](docs/benchmark.md) · [Reconstruct results](docs/snapshot-metrics.md) · [Visualize faults](examples/preview/README.md) · [Add a policy](docs/development.md) · [Code map](docs/code-map.md)

How much does a manipulation policy rely on timely, reliable touch? RoboTouch
changes what the policy observes at the fingertips while keeping the task,
simulator and policy fixed. Actions feed back into the scene, so a fault can
change the next contact and all subsequent observations.

```mermaid
flowchart LR
    S[Simulator] -->|Fingertip RGB| F[Clean or one causal fault]
    F --> P[Policy preprocessing]
    S -->|Camera RGB and robot state| P
    P --> M[Visuo-tactile policy]
    M -->|Actions| S
    S -->|Task outcome| R[Success rates and relative drops]
```

| What can fail? | Dimension | Interventions |
| --- | --- | --- |
| Is a sample available? | Observation Availability | A1 stream absence, A2 frame erasure |
| Does the signal represent the contact? | Signal Fidelity | F1 response drift, F2 sensitivity loss, F3 persistent artifact, F4 dead patch, F5 shape distortion, F6 residual imprint, F7 saturation |
| Is the signal timely? | Temporal Integrity | T1 latency, T2 sample and hold, T3 sensor skew |
| Is it assigned to the right place? | Contextual Consistency | C1 sensor swap, C2 frame misregistration |

The [method guide](docs/benchmark.md) maps each intervention to its operator,
the four policy interfaces and the metrics. A group pairs **one task and one
seed** across Clean and all 14 faults. The frozen protocol is
[`v5-response-v2`](docs/noise-baseline.md), severity S5, `start_index=1`.

> **Reproduction status.** The release reconstructs historical accepted counts.
> The report covers 29 model–task pairs, the archive covers 30, and the VTLA
> checkpoint and F6 recovery constants need reconciliation. The report's
> numerical tables remain unverified. See [known differences](docs/benchmark.md#report-and-archive).

## 1. Rebuild the observed results

From a source checkout with Python 3.10+ and the standard library, run

```sh
git clone git@github.com:yanglei18/RobTouch.git
cd RobTouch
python3 -B scripts/paper_reproduce.py tables --model all --output ../robtouch-results
```

Use a new output directory. Open `RESULTS.md` for task-level rates,
`snapshot-by-axis.csv` for each fault, dimension and task, and
`snapshot-task-scopes.csv` to compare task coverage. The command reads
[450 archived count rows](examples/reproduction/results/measured-task-condition.csv)
without loading a policy or starting a simulator.

| Historical simulation snapshot | Tasks | Accepted / planned groups | Clean | Mean over 14 faults | mRD |
| --- | ---: | ---: | ---: | ---: | ---: |
| N0-TWAM | 8 | 790 / 800 | 70.03% | 64.79% | 7.47% |
| ACT · UniVTAC | 8 | 793 / 800 | 35.54% | 21.71% | 38.92% |
| FTP-1 | 6 | 527 / 600 | 59.05% | 45.94% | 22.20% |
| N0-VTLA · locally trained mixed8 | 8 | 135 / 160 | 52.14% | 51.10% | 1.99% |

Each task has equal weight. Only accepted groups enter its denominator.
The model snapshots differ in task coverage, checkpoints and seed coverage.
Use [the metric definitions and Python example](docs/snapshot-metrics.md)
to analyze a cohort or restrict the comparison to shared tasks.
The available counts cannot support paired tests across models.

## 2. See how a fault evolves

Install FFmpeg separately. The offline gallery renders synthetic tactile RGB
at 60 Hz using the reference template. It illustrates the operators without
running a policy.

```sh
python3 -m venv ../robtouch-env
../robtouch-env/bin/python -m pip install -e '.[preview]'
../robtouch-env/bin/python examples/preview/render_dynamic_noise.py --output ../robtouch-gallery
```

Open `../robtouch-gallery/index.html`. For recorded inputs, follow the
[preview guide](examples/preview/README.md). Claims about a model's actual
input require evidence at its policy boundary.

## 3. Extend the benchmark

| Goal | Entry point |
| --- | --- |
| Score your own counts | [`robotactile.benchmark.summarize`](src/robotactile/benchmark.py) |
| Add a policy or simulator | [Developer guide](docs/development.md) · [Python interfaces](src/robotactile/api.py) |
| Understand the frozen timing and dose | [Reference protocol](docs/noise-baseline.md) · [Optical response](docs/optical-response-v2.md) |
| Trace model weights and missing assets | [Model pins](docs/paper-model-versions.md) · [Reproduction guide](docs/paper-reproduction.md) |
| Prepare a new simulation | [External assets](docs/external-assets.md) · [Deployment](docs/reproducible-deployment.md) |
| Follow a running batch | [Read-only monitoring](docs/monitoring.md) · [Controller lifecycle](docs/control-lifecycle.md) |

RobTouch retains the `robotactile` import path and `robotactile-next` CLI
for compatibility with frozen model configurations. The optional extras
are `preview`, `gpu` (NVML), `zmq` (model transport) and `dev`. Closed-loop
evaluation needs a Linux runtime, simulator, model environments, weights
and task assets supplied separately. The included protocol excerpts do
not constitute a complete execution bundle.

[Contributing](CONTRIBUTING.md) · [Security](SECURITY.md) · [Provenance](docs/provenance.md) · [Apache 2.0](LICENSE) · [Notice](NOTICE) · [Third-party notices](THIRD_PARTY_NOTICES.md)
