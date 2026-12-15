# Evaluate your policy in closed loop

See [the toy loop](../examples/03_closed_loop.py) for a self-contained episode.
Use [`evaluate_pair`](../src/robtouch/evaluation.py) from your existing
evaluation code. The [integration template](../examples/04_evaluate_policy.py)
shows where to plug in your simulator, model, weights and input transforms.
Importing the helper never launches a job or loads a checkpoint.

## Connect the adapters

Each factory receives a `ResourceScope` and returns a fresh adapter. Register
partial acquisitions with `scope.own(resource)` if setup can fail. The loop
closes both returned adapters. Keep model weights fixed and reset RNGs, history,
pending actions and any remote session state for each episode.

Implement `ClosedLoopPolicy` with a `PolicyIdentity` for your actual checkpoint,
configuration and action space. Store the instruction during `reset(context)`.
For example, add this factory to a copy of the integration template.
Here `open_model` is your loader and `identity` describes the loaded model.

```python
def make_policy(scope):
    model = open_model()
    return PolicyAdapter(
        identity=model.identity,
        begin=model.reset,
        predict=model.predict,
        advance=model.commit,
        cancel=model.abort,
        release=model.close,
    )
```

In `model.predict(observation)`, preprocess only the delivered observation
and the instruction saved at reset. Return finite floating NumPy actions
in the backend's units, shaped `[H, 8]`
(`[1, 8]` for one step). In `commit(execution)`, advance history only with
`executed_actions` and `delivered_observations`. A chunk can end early.
Discard pending state on `abort(reason_code)` and release resources in `close()`.

Implement `SimulationBackend` with the same action spec. Return a `ResetReceipt`
with the actual simulator state hash and `diagnostics["native_step_id"]`.
`observe()` returns a clean `EvaluationRecord`. `execute(actions)` returns an
`ExecutionBatch` with clean transitions and native task signals. The loop applies
the fault once before policy delivery. Never call `apply_fault` in either adapter
or read clean simulator data inside the policy.

## Compare matched episodes

Use your existing `PolicyEpisodeContext`, `EpisodeLimits`, factories and selected
`FaultManifest`. Supply the matching rest bundle if required by the operator.

```python
from robtouch import api, evaluate_pair

spec = api.EpisodeSpec(
    context=context,
    limits=limits,
    backend_factory=make_backend,
    policy_factory=make_policy,
    fault=manifest,
    rest_references=rest_bundle,  # None for operators without a rest reference
)
clean, perturbed = evaluate_pair(spec, second_episode_id=next_opaque_id)
if perturbed.failure or perturbed.cleanup_errors or not perturbed.cleanup_completed:
    raise RuntimeError(perturbed.failure, perturbed.cleanup_errors)
for label, result in (("Clean", clean), (manifest.operator_id, perturbed)):
    print(label, result.outcome, result.action_count, result.query_count)
```

Supply a fresh opaque string for `next_opaque_id`. Keep condition names out
of both episode IDs because the policy sees them at reset. The helper reuses
the task, seeds and budgets. It stops on Clean execution or
cleanup errors and checks the second reset against the Clean state hash before
inference. A reset mismatch appears in `perturbed.failure`. Inspect
`perturbed.delivery` for activation and validation before interpreting outcomes.
This local comparison does not establish neural input consumption or formal
[benchmark acceptance](noise-baseline.md).
