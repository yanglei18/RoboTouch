# Extending RobTouch

Use the [public Python API](../src/robotactile/api.py) from a pinned checkout.
The examples below use the existing `robotactile` namespace. The API is
experimental and can change between 0.x releases.

For analysis without a simulator, import `robotactile.benchmark` directly.
The [counts example](snapshot-metrics.md#use-the-python-api-with-your-own-counts)
demonstrates an individual task–fault comparison and an aggregate worst fault.
The [method guide](benchmark.md) connects those metrics to the intervention.

## Add a policy in your own Python process

Start with the schema for a built-in adapter. This describes the expected
configuration without constructing the model.

```python
from robotactile.api import native_config_schema

print(native_config_schema("act"))
```

1. Implement [ClosedLoopPolicy](../src/robotactile/model_support/closed_loop/interfaces.py).
   Keep model identity explicit. Separate inference from committing executed
   actions. Reset policy state at each condition and release owned resources
   on close. The shared kernel owns the perturbations.
2. Describe the constructor, injected runtime and validated parameters in a
   [NativeAdapterSpec](../src/robotactile/adapter_config.py). Pass the same
   adapter mapping to schema discovery and policy creation.
3. Keep the model checkpoint, stats, action semantics and sampling cadence
   attached to the new experiment identity. Use a separate output directory.

```python
from robotactile.api import AdapterConfig, NativeAdapterSpec, native_registry

def build_policy(spec: NativeAdapterSpec, runtime, cfg: AdapterConfig):
    # The caller supplies a trusted constructor and a configuration for "my_policy".
    catalog = {"my_policy": spec}
    registry = native_registry({"my_policy": runtime}, adapters=catalog)
    return registry.create(cfg)
```

An explicit catalog replaces the built-in catalog for that registry instance.
Registrations are local to the Python process. A separate batch-service CLI
process needs its own deployed adapter and factory bindings. See the
[deployment guide](reproducible-deployment.md) before preparing a batch.
Neither the snippet nor the offline preview starts a closed-loop evaluation.

## Extension points

Read the [contributing guide](../CONTRIBUTING.md) and
[deployment workflow](reproducible-deployment.md). Develop in a separate checkout
with external output directories. Pin the exact source commit when importing
`robotactile.api` or depending on implementation details in `kernel`,
`model_support` and the control modules. Preserve existing batches' frozen
schemas, factory paths, manifests, hashes and result selection rules across refactors.

| Extension | Interfaces and constraints |
|---|---|
| Policy | `robotactile.api.ClosedLoopPolicy`, `PolicyIdentity` and `ActionPlan`. Configure with `native_config_schema`, `decode_native_config` and `native_registry`. |
| Task or simulator | `SimulationBackend`, `ResetReceipt`, `ExecutionBatch` and `EvaluationRecord`. Preserve explicit reset, action and success criteria. |
| Episode | `EpisodeSpec`, `EpisodeLimits`, `run_episode` and `ResourceScope`. Preserve resource ownership and cleanup. |
| Tactile input | `OpticalSensor`, `optical_record` and `FaultSession`. Capture actual model inputs via `TorchInputCapture` or the input evidence transport. |
| Fault or protocol | `src/robotactile/kernel/` and `noise_contract.py`. Use the shared compiler and manifest. Implement each fault once, outside policy adapters. |
| Native integration | `src/robotactile/integrations/` and `model_support/`. Supply external source and weights separately. Record factory paths and source pins. |
| Results and monitoring | `scoring.py`, `batch_records.py` and `dashboard/`. Read original artifacts without changing acceptance or retry state. |
| Control and publication | Per-lane publication in `controller.py` and individual RPCs in `coordinator.py`. See the [control baseline](control-baseline-63f.md). |

### Policy and native configuration

Expose `identity` and implement `reset(context)`, `infer(observation)`,
`commit(execution)`, `abort(reason_code)` and `close()`. Inference maps the
policy-visible `ObservationRecord` to an `ActionPlan`. Pass the actual
`PolicyExecution` to `commit` and count only executed actions. Include checkpoint
and configuration hashes, action specification and tactile capabilities in
`PolicyIdentity`. The shared episode path applies faults.

Declare native parameters with `NativeAdapterSpec` and `ConfigField`. Inspect
fields with `native_config_schema(name)`. Native `AdapterConfig.options` accepts
only the `identity` and `parameters` objects. `decode_native_config` preserves
the original JSON and hash. The constructor supplies omitted optional defaults.

Inject resources via `native_registry(resources, adapters=...)`. An explicit
catalog replaces built-ins. Construct the adapter first and start clients during
reset or inference. Factories that need no configuration wrapper can use
`Registry.register(name)`. Register trusted code explicitly. JSON cannot import
third-party modules automatically.

### Simulation backends and faults

Declare `backend_id`, `action_spec` and `success_predicate_id`. Implement
`reset(context) -> ResetReceipt`, `observe() -> EvaluationRecord`,
`execute(actions) -> ExecutionBatch` and `close()`. Return the evaluator's clean
record from `observe` and actual clean transitions from `execute`. Explicitly
rejected actions produce no observations and consume no executed actions.
The frozen rejection policy determines eligibility. Report uncertain execution
as a boundary or infrastructure error without fabricating successful transitions.

For a new operator in an existing input domain, use the shared compiler,
manifest and `FaultSession`. Extend kernel contracts for new input domains or
validation requirements. Bind layout, rest reference, timing and calibration
to the new version. Avoid duplicating perturbations in policy or backend
preprocessing. Use `ResourceScope` to distinguish borrowed services from owned
resources and keep shared services available to other workers and episodes.

See `integrations/univtac.py` for resource acquisition and passive evidence
capture. Implement the actual interface and data contracts. Legacy object
conversion stays in optional `compat`, so new integrations need no legacy
repository imports. Keep `examples/deployment/legacy_*.py` names intact for
frozen factory paths.

### Control and versioning

Read the [control lifecycle](control-lifecycle.md) and
[63f recovery boundaries](control-baseline-63f.md). Pair the controller and
QueueLedger with the same RPC/Future interface. Keep later batched calls and
separate helpers out of that loop. Displays have no scheduling or retry authority.
A missing acknowledgment alone cannot authorize another attempt.

Define new tasks, models, faults and input domains in separate versioned contracts.
Obtain experiment authorization before batch preparation. Compiler, validator,
schema, registry and factory path changes may alter artifact identity. Document
the impact on pinned versions and preserve historical readability. Even scheduling
changes require a distinct execution lineage with the scientific settings intact.

Report synthetic CPU checks, native dependency checks, encoder captures,
closed-loop runs and formal cohorts separately. See the contributing guide for
commands. Bind each result to its actual SHA and environment. This documentation
pass added no tests and ran no tests, builds, audits, deployments or services.

### Tactile sampling and buffer ownership

The restored path leaves the former `hooks/sensor_sampling.py` diagnostic hook
disabled and retains [historical depth buffer aliasing](control-baseline-63f.md).
The following requirements apply to future changes. Keep raw camera depth in
meters. Allocate separate storage for millimeter height maps and uint8 display
images. In-place operations on `view` or `reshape` outputs can overwrite camera
storage. Changes to formulas, refresh cadence, clipping or optical calibration
require authorization for the corresponding experimental change.

For RGB/depth diagnostics, record sensor and camera frame IDs, timestamp, raw
depth range, optical indentation and output hashes from the same sample.
Repeated RGB alone cannot establish stale input. Report threshold or calibration
mismatches separately and obtain authorization before changing them. Preserve
image values and acceptance thresholds. Local changes leave frozen workers
unchanged. Independent diagnostics produce no formal acceptances.

Contact phase uses the observation mapping's far plane and hysteresis. TacEx
optical indentation uses its calibrated camera-to-gel distance. An object can
enter the phase interval before it indents the optical surface. Depth may vary
while markerless RGB remains at its background value. Report missing prerequisites
for an optical response in this case. Neither a capture timeout nor an optical
signal at the policy can be inferred from static RGB or marker animation.
N0 EE8 consumes `rgb`, distinct from `rgb_marker`. Replay diagnostics read the
delivered payload in `transition.clean_record`. Extra observe or render calls
would change sampling timing.

### Explicit ACT 120 Hz derivation

In the new manifest's compiler inputs, set `sampling_transform` to
`physical_60_to_120hz_v1` and `sample_period_s=1/120`. The implementation in
`kernel/sampling.py` reconstructs events from the original 60 Hz inputs using
the same seed, then converts the grid. It requires `start_index=1` and an
even-length target window. Unmarked 60 Hz paths remain unchanged.

Convert frame counts and periods to preserve physical duration. Retain dose,
fractions and physical time constants. Regenerate causal source maps for T1/T3
instead of doubling every parameter. The conversion leaves model selection,
task budgets, retry authorization and frozen manifests untouched. See
[deployment](reproducible-deployment.md#act-sampling-frequency-and-episode-limits)
for native request and `EpisodeLimits` consistency.
