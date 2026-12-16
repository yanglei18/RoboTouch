# Connect a NumPy model and a simulator

With RoboTouch installed, run [the complete example](../../examples/07_custom_task.py)
from the repository root. Choose a new output directory for each run.

```sh
python examples/07_custom_task.py --output-dir robotouch-output/my-first-task
```

The example pairs a proportional controller with a synthetic contact simulator.
It requests all 15 conditions for one seed and prints a summary and the report
path. Custom runs are exploratory and ineligible for formal acceptance.

## 1. Replace the predictor

Start with the example's `predict(obs)`. Read only the delivered observation.
Return a finite floating-point NumPy array of shape `[8]` for one action or
`[H, 8]` for a chunk. The action coordinates and units must match the simulator.
The example holds position when either image is absent. Choose a response your
model actually supports and declare it in `api.PolicyIdentity`.

Use `Policy.from_callable(predict, identity=identity)` for a pure function.
Supply your system ID, checkpoint SHA-256 and a digest of the actual settings.
The example hashes a no-weights marker because the controller has no checkpoint.

For recurrent models, construct a new callable for each episode.

```python
def make_predictor(scope):
    session = scope.own(open_model_session())  # A resource with close()
    return MyPredictor(session)

policy = Policy(make_predictor, identity=identity)
```

Implement `MyPredictor.__call__(obs)`. Optional hooks are `reset(context)`,
`commit(execution)`, `abort(reason_code)` and `close()`. Advance history from
`execution.executed_actions` and `execution.delivered_observations` in
`commit`. An episode can end partway through a chunk. The episode scope
closes the predictor and simulator once, even if you register either with
`scope.own` during construction. Register separately owned resources as
soon as they open.

## 2. Replace the simulator

Swap `lambda scope: ContactSimulator(rest)` for your simulator factory. Give
`Environment` your backend ID, action specification and success predicate ID.
Use [ContactSimulator](../../src/robotouch/sdk/demo.py) as a reference for these
four members.

| Member | Contract |
| --- | --- |
| `reset(context)` | Apply the episode seeds. Return `api.ResetReceipt` with the episode ID, both seeds, actual initial state digest, native reset ID and `diagnostics={"native_step_id": self.native_step_id}`. |
| `observe()` | Return a clean `api.EvaluationRecord` at the current step without advancing. Start at index 0. |
| `step(action)` | Execute one action and return the native task outcome as an `api.BackendSignal`. The adapter reads the resulting observation even for a terminal action. |
| `native_step_id` | Expose the simulator's current integer step ID. It must increase after each action. |

For synchronized optical sensors, use `api.optical_record` with clean left and
right RGB arrays, true timestamps, calibration identities, contact phases,
vision and proprioception. Replace **both** demo assets with your own rest
references and spatial calibration. Match each sensor's calibration hash to
its rest reference. Keep fault injection in the runner.

For multiple source samples per action or explicit action refusals, implement
`api.SimulationBackend` directly. The simple adapter assumes every returned
step executed one action.

## 3. Evaluate and read the report

In `build_benchmark()`, set the task name, instruction, episode seeds, actual
sampling rate, action budget and operator seed. Keep the same reset state across
conditions for each seed. The runner checks its digest against Clean.

```python
bench = build_benchmark()
results = bench.evaluate(output_dir=Path("robotouch-output/my-second-task"))
print(results.summary())
print(results.report_path)
```

Read the condition status alongside the task outcome. For example,
`not_triggered` means the required intervention did not activate. Count it
separately from task failures.
