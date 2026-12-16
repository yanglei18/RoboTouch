# Code map

Start with [the RoboTouch method guide](benchmark.md). Pick the smallest
interface that fits your inputs.

| Your starting point | Entry point | What you supply |
| --- | --- | --- |
| First CPU run | [`robotouch evaluate --demo`](local-runs.md) | A new output path |
| Offline fault preview | [`robotouch visualize`](visualize.md) | A fault code such as `F4` |
| RGB arrays | [`robotouch.TactileFault`](data-format.md) | Synchronous finger pairs and any required calibration |
| Custom task | [`robotouch.Policy` and `robotouch.Environment`](custom-task.md) | A predictor, a step-based simulator and task references |
| Approved task files | [`robotouch.Benchmark`](local-runs.md#use-your-own-model) | Model and environment factories, the task instruction and task assets |
| UniVTAC and Isaac Sim | [`insert_hole` binding](../examples/real_task/README.md) | An installed simulator, external assets and a QPOS8 policy |
| Policy and simulator | [`robotouch.evaluate_pair`](policy-adapter.md) | Two adapter factories and an episode specification |
| PyTorch checkpoint | [`robotouch.TorchPolicy`](pytorch.md) | A module, input transform, action decoder and identity |
| Clean and all 14 faults | [`robotouch.evaluate_all`](evaluate-all.md) | One `BenchmarkTask` per task and a new output directory |
| Interrupted local run | [`resume=True`](resume.md) | A matching run ID, inputs and unfinished checkpoint |
| Local results | [`robotouch.Results.load`](result-export.md) | A directory of saved reports |
| Existing deployment | [`robotouch`](reproducible-deployment.md) | A complete execution bundle |

**Migration.** Use `robotouch` for the distribution, imports and CLI.
Replace `robotactile.*` with `robotouch.*` and `from robtouch import …`
with `from robotouch import …`. SDK modules such as `robtouch.demo` now
live under [`robotouch.sdk`](../src/robotouch/sdk/). Both old import names
and the commands `robotactile-next` and `robtouch` remain compatibility aliases.
Install the checkout in a fresh environment so an older distribution cannot
shadow these aliases. Keep recorded schema names, component IDs and hashes
unchanged when reading existing experiment plans and artifacts.

The array preview and local episode helper do not
invoke the batch scheduler, publish outcomes or update a ledger.

Follow one tactile sample from `optical_record` through `open_fault` to `policy.infer` in the
[episode engine](../src/robotouch/engine.py). The RoboTouch CLI is
`robotouch` (`robotouch.cli:main`). The experimental Python API lives
in `robotouch.api`. Pin the source commit and actual archive hash separately.

| Path under `src/robotouch/` | Responsibility |
|---|---|
| `sdk/` | Array helpers, demo backend, evaluation and result export |
| `kernel/` | Fault operators, causal state, manifests, rest references, calibration and sampling grids |
| `noise_contract.py`, `noise_baseline.py`, `noise_baseline.json` | Versioned contract compilation and baseline checks for new batches |
| `protocol.py`, `engine.py`, `session.py`, `runner.py` | Frozen protocols, episode execution, fault delivery and runtime limits |
| `models.py`, `adapter_config.py`, `registry.py` | Explicit model catalog, configuration decoding and runtime resource injection |
| `model_support/policies/`, `model_support/assets/` | Observation and action adapters, external asset identity checks |
| `model_support/closed_loop/`, `model_support/execution/` | Policy and backend interfaces, action execution contracts |
| `integrations/univtac_backend/` | UniVTAC task registry, simulator lifecycle, observation, reset and hooks |
| `deployment.py`, `fleet.py`, `batch_service.py` | Declared file transfers, fleet management and the single batch service |
| `controller.py`, `coordinator.py`, `supervisor.py`, `worker.py` | Scheduling, RPC, worker lifecycle and resource isolation |
| `ledger.py`, `publisher.py`, `batch_records.py` | Execution ledger, publication and accepted record readers |
| `benchmark.py` | Fault names, task sets and relative drops from accepted counts |
| `noise_validation.py`, `input_validation.py`, `scoring.py` | Input and delivery evidence validation, offline scoring |
| `dashboard/`, `operations/` | Read-only displays, GPU telemetry and operational interfaces |

Use `examples/deployment/` for portable preparation examples, `examples/preview/`
for offline previews and `examples/protocols/` for versioned templates.
`tests/` and `scripts/` contain regressions and development and distribution
checks. Supply production batches and external environments separately.

Follow the call graph in `controller.py` for active control flow. Some
`controller_*.py` helpers reflect earlier designs. See the [archive identities](provenance.md#historical-control-archives)
and [lifecycle and isolation rules](control-lifecycle.md). Keep displays and
routine polling free of recovery and retry side effects.

See [model versions](paper-model-versions.md) for the four model identities and mixed8.
Preserve compatibility namespaces and legacy factory paths referenced by
frozen configurations, archives or external callers. Obtain native source,
weights, Isaac environments and task-specific evidence as [external assets](external-assets.md).
Keep full experiment outputs, runtime environments and private operational
records outside the source distribution.

See [development](development.md) for extension interfaces and
[reproducible deployment](reproducible-deployment.md) for execution order.
