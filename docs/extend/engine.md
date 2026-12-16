# Change the engine or add a native adapter

Use the [public Python API](../../src/robotouch/api.py) from a pinned checkout.
The API is experimental and can change between 0.x releases.

If you already have a stream of tactile observations, begin with
[fault delivery](#apply-a-fault-to-an-observation-stream). If you are
connecting a policy and simulator, use the [episode engine](#run-one-closed-loop-episode)
to handle delivery for you. Applying a fault in both places would corrupt
the input twice.

## Apply a fault to an observation stream

For raw RGB pairs start with [`TactileFault`](../faults/images.md). For
evaluator records use `apply_fault` on an entire sequence or `open_fault`
when a new sample arrives at each tactile tick. Both functions maintain a
separate fault history per session.

```python
from robotouch.api import open_fault

def deliver_episode(clean_records, consume, *, manifest=None, rest=None):
    session = open_fault(manifest, rest_references=rest)
    for record in clean_records:
        delivered = session.deliver(record)
        consume(delivered.observation)
    return session.finalize()
```

- Supply consecutive clean `EvaluationRecord` objects from one episode,
  starting at index zero. Use [`optical_record`](../../src/robotouch/observations.py)
  to pack each pair of fingertip images with its timestamp, sensor identities,
  contact phases, vision and proprioception.
- Leave `manifest` unset for Clean. For a fault, supply a `FaultManifest`
  and the matching rest bundle when the operator requires one.
- `consume` receives the policy-visible observation. It can buffer inputs
  between policy queries. Deliver every source sample even if the policy
  acts at a lower rate. Keep provenance in the evaluator.
- Finalize once at the end of the episode. The returned delivery record
  describes the stream. A task outcome also requires a simulator and a
  success check.

## Add a policy in your own Python process

Start with the schema for a built-in adapter. This describes the expected
configuration without constructing the model.

```python
from robotouch.api import native_config_schema

print(native_config_schema("act"))
```

1. Implement [ClosedLoopPolicy](../../src/robotouch/model_support/closed_loop/interfaces.py).
   Keep model identity explicit. Separate inference from committing executed
   actions. Reset policy state at each condition and release owned resources
   on close. The shared kernel owns the perturbations.
2. Describe the constructor, injected runtime and validated parameters in a
   [NativeAdapterSpec](../../src/robotouch/adapter_config.py). Pass the same
   adapter mapping to schema discovery and policy creation.
3. Keep the model checkpoint, stats, action semantics and sampling cadence
   attached to the new experiment identity. Use a separate output directory.

```python
from robotouch.api import AdapterConfig, NativeAdapterSpec, native_registry

def build_policy(spec: NativeAdapterSpec, runtime, cfg: AdapterConfig):
    # The caller supplies a trusted constructor and a configuration for "my_policy".
    catalog = {"my_policy": spec}
    registry = native_registry({"my_policy": runtime}, adapters=catalog)
    return registry.create(cfg)
```

An explicit catalog replaces the built-in catalog for that registry instance.
Registrations are local to the Python process. A separate batch-service CLI
process needs its own deployed adapter and factory bindings. See the
[deployment guide](../operations/README.md) before preparing a batch.

## Run one closed-loop episode

[Example 03](../../examples/03_closed_loop.py) traces a matched pair.
[Example 04](../../examples/04_evaluate_policy.py) runs a controller against a
toy task with success and failure states. Follow the [adapter guide](policy.md)
to replace its controller and simulator.
Use the lower-level function below for explicit control over one episode.

The following function is an integration example. Supply factories for
your own [`SimulationBackend` and `ClosedLoopPolicy`](../../src/robotouch/model_support/closed_loop/interfaces.py).
Each factory receives a `ResourceScope` and returns its adapter. The
[episode engine](../../src/robotouch/engine.py) manages their lifetimes.

```python
from robotouch.api import run_episode

def evaluate(context, limits, make_backend, make_policy, *, fault=None, rest=None):
    result = run_episode(
        context=context,
        limits=limits,
        backend_factory=make_backend,
        policy_factory=make_policy,
        fault=fault,
        rest_references=rest,
    )
    print(result.outcome, result.query_count, result.action_count)
    return result
```

1. Build a `PolicyEpisodeContext` with an opaque episode ID, task,
   initial seed, exogenous seed, instruction and action specification.
   Use the task's `EpisodeLimits`. The backend must return a matching
   reset receipt including its native step ID.
2. Run Clean with the default `fault=None`. For each fault, create a fresh
   episode with its own ID. Preserve the task, both seeds, instruction,
   action specification and limits. Pass the selected manifest and any
   required rest bundle. The backend continues to emit clean observations.
3. Inspect `result.failure` and `result.cleanup_errors` alongside
   `result.outcome`. Distinguish policy queries from executed actions when
   a single prediction contains an action chunk. For batch evaluation use
   the [deployment workflow](../operations/README.md) and its acceptance
   rules before [aggregating counts](../archive/metrics.md#use-the-python-api-with-your-own-counts).

## Extension points

Read the [contributing guide](../../CONTRIBUTING.md) and
[deployment workflow](../operations/README.md). Develop in a separate checkout
with external output directories. Pin the exact source commit when importing
`robotouch.api` or depending on implementation details in `kernel`,
`model_support` and the control modules. Preserve existing batches' frozen
schemas, factory paths, manifests, hashes and result selection rules across refactors.

| Extension | Interfaces and constraints |
|---|---|
| Policy | `robotouch.api.ClosedLoopPolicy`, `PolicyIdentity` and `ActionPlan`. Configure with `native_config_schema`, `decode_native_config` and `native_registry`. |
| Task or simulator | `SimulationBackend`, `ResetReceipt`, `ExecutionBatch` and `EvaluationRecord`. Preserve explicit reset, action and success criteria. |
| Episode | `EpisodeSpec`, `EpisodeLimits`, `run_episode` and `ResourceScope`. Preserve resource ownership and cleanup. |
| Tactile input | `OpticalSensor`, `optical_record` and `FaultSession`. Capture actual model inputs via `TorchInputCapture` or the input evidence transport. |
| Fault or protocol | `src/robotouch/kernel/` and `noise_contract.py`. Use the shared compiler and manifest. Implement each fault once, outside policy adapters. |
| Native integration | `src/robotouch/integrations/` and `model_support/`. Supply external source and weights separately. Record factory paths and source pins. |
| Results and monitoring | `scoring.py`, `batch_records.py` and `dashboard/`. Read original artifacts without changing acceptance or retry state. |
| Control and publication | Per-lane publication in `controller.py` and individual RPCs in `coordinator.py`. See the [control lifecycle](../operations/controller.md). |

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

Read the [control lifecycle](../operations/controller.md) and
[control archive identities](../provenance/README.md#historical-control-archives). Pair the controller and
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
commands. Bind each result to its actual SHA and environment.

### Tactile sampling and buffer ownership

The restored path leaves the former `hooks/sensor_sampling.py` diagnostic hook
disabled and retains [historical depth buffer aliasing](../operations/controller.md#historical-compatibility).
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
[deployment](../operations/README.md#act-sampling-frequency-and-episode-limits)
for native request and `EpisodeLimits` consistency.
