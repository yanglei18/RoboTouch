# Where to change RoboTouch

For a policy that already predicts joint targets, start with the
[one-file adapter](../../README.md#evaluate-your-model). You can leave the
engine and the fault definitions alone.

| What you want to change | Start with | Example |
|---|---|---|
| The controller | [Policy callbacks](policy.md) | [Compare two episodes](../../examples/04_evaluate_policy.py) |
| The network or its recurrent state | [PyTorch policy](pytorch.md) | [Load a module](../../examples/05_pytorch_policy.py) |
| The simulator or task | [Custom task](simulator.md) | [Connect a NumPy environment](../../examples/07_custom_task.py) |
| The set of tasks | [Multi-task evaluation](task-suite.md) | [Build a task suite](../../examples/06_evaluate_all.py) |
| The tactile observation stream | [Sensor operators](engine.md#apply-a-fault-to-an-observation-stream) | [Feed your own images](../faults/images.md) |

For native adapters and changes to the engine, see [extension points](engine.md#extension-points).

## Follow one observation through the code

A simulator produces a clean observation. The fault operator transforms the
touch channels. The policy reads the delivered observation and predicts joint
targets. To follow this sequence in the [episode engine](../../src/robotouch/engine.py),
start at `optical_record`, then look for `open_fault` and `policy.infer`.

<details>
<summary>Which module owns each step?</summary>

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

</details>

For [batch evaluation](../operations/README.md), start in `controller.py`
and follow the active calls. Dashboard polling must remain read-only.
See [controller lifecycle](../operations/controller.md) for recovery rules.

<details>
<summary>Upgrading from an older package name</summary>

Use `robotouch` for the distribution, imports and CLI.
Replace `robotactile.*` with `robotouch.*` and `from robtouch import …`
with `from robotouch import …`. SDK modules such as `robtouch.demo` now
live under [`robotouch.sdk`](../../src/robotouch/sdk/). Both old import names
and the commands `robotactile-next` and `robtouch` remain compatibility aliases.
Install the checkout in a fresh environment so an older distribution cannot
shadow these aliases. Keep recorded schema names, component IDs and hashes
unchanged when reading existing experiment plans and artifacts.

Keep legacy factory paths available for [archived configurations](../archive/README.md).

</details>
