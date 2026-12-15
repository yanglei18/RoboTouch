# Evaluate your policy in closed loop

[Run the example](#run-the-example) · [Connect a model](#connect-a-model) ·
[Connect a simulator](#connect-a-simulator) · [Interpret the pair](#interpret-the-pair)

[Example 04](../examples/04_evaluate_policy.py) is a single Python file.
It runs a deterministic task twice with the same controller and initial state.
The second run swaps the left and right tactile images starting at frame 1.
Each action changes the images that the controller sees next.

## Run the example

From the repository root, use Python 3.10 or newer. If you completed the
[quick start](../README.md#quick-start), run only the last line.

```sh
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -e .
python examples/04_evaluate_policy.py
```

The example runs locally on CPU with NumPy. It needs no external simulator,
checkpoint, dataset, credentials or service. It prints the two outcomes and
the first coordinate of every executed target.

```text
Clean: success | queries=3 actions=3 delivery_valid=True
  Executed q[0]: 0.250 -> 0.125 -> 0.000
C1_sensor_identity_misrouting: task_failure | queries=3 actions=3 delivery_valid=True
  Executed q[0]: 0.250 -> 0.375 -> 0.500
```

**Why the paths diverge.** The first joint starts at 0.375. A positive
position makes the left fingertip brighter. The controller moves 0.125
toward the dimmer side. Frame 0 reaches both runs unchanged, so both
first targets are 0.250. At frame 1, C1 reverses the observed brightness
difference. The controller now moves away from the center.

The toy backend reports success within 1/64 of zero and task failure at
an absolute position of 0.5 or greater. Both outcomes are expected. The
delivery check can pass even when the controller misses the goal.

## Connect a model

Copy the file into your own project. The installed package provides the
engine and the [toy backend](../src/robotouch/sdk/demo.py). For a PyTorch
checkpoint, start with [example 05](pytorch.md). Once the policy and
backend agree on inputs and actions, [evaluate all 15 conditions](evaluate-all.md).

```sh
cp examples/04_evaluate_policy.py my_eval.py
python my_eval.py
```

| Your starting point | Where to edit in the copy |
| --- | --- |
| A stateless controller compatible with this toy task | Replace `predict(observation)` and update the identity in `make_policy()`. |
| A checkpoint or a stateful model | Replace `make_policy(scope)`. Bind your model's callbacks as shown below. |
| A model that needs cameras, different robot state or different actions | Also replace `make_spec()` and supply your simulator. |
| Existing RoboTouch adapters | Pass the two factories directly to `api.EpisodeSpec`. Call `robotouch.evaluate_pair` from your own code. |

### Inputs and actions

The engine applies a fault **once**, before the policy sees the observation.
Use the delivered data for preprocessing, including any history updated
after an action. Keep clean observations, provenance, condition labels and
simulator state outside the policy.

| Field | What the policy receives |
| --- | --- |
| `observation.sensor("left").payload` and `.sensor("right").payload` | Each present image is an RGB `uint8` array of shape `[H, W, 3]`. The centering pair uses 32 × 32 and the all-fault CPU example uses 64 × 64. Preserve slot order. |
| `observation.vision` | Camera name to image array. The demo supplies an empty mapping. Use the camera names and views required by your checkpoint. |
| `observation.proprio` | Robot state. The demo supplies eight positions. Use your model's own state layout, units and normalization. |
| `observation.step_index` | The current observation index. The adapter attaches it to the action plan. |
| `context.instruction` | Task instruction supplied to the reset callback. Save it for the episode. |

Treat incoming arrays as read-only. For missing samples, check
`payload_present` and `payload is None` before stacking. Preserve the model's
declared missing-input behavior. Never substitute the clean frame. A policy
that requires both images should declare `supports_structural_absence=False`
and reject unsupported inputs explicitly.

Return a finite floating-point **NumPy array** of shape `[H, 8]` with
`H >= 1`. Convert a single target `[8]` with `target[None, :]`. Remove the
batch dimension from a model output of shape `[1, H, 8]`. Undo action
normalization before returning the array. For PyTorch, use inference mode
and convert the final tensor with `actions.detach().cpu().numpy()`.

Use the same [action specification](../src/robotouch/model_support/action_specs.py)
in the context, policy identity and backend. The demo uses `qpos8_next_step`
for absolute next joint targets. `ee8_absolute` uses XYZ, quaternion
`(w, x, y, z)` and gripper position. A delta action requires your model's
own conversion to the selected absolute representation.

### Bind a checkpoint or recurrent policy

In your copy, replace `make_policy` with the following pattern. The
`my_project` imports in this guide stand for your own code. Here the loader
returns a model with reset, preprocessing, prediction and cleanup methods.
Adapt their names and signatures to your implementation.

```python
from my_project.policy import load_model

def make_policy(scope):
    model = scope.own(load_model())  # The scope calls model.close() once.

    def predict(obs):
        left = obs.sensor("left").payload
        right = obs.sensor("right").payload
        if left is None or right is None:
            raise ValueError("This model requires both fingertip images")
        inputs = model.preprocess(
            tactile=np.stack([left, right]),
            cameras=obs.vision,
            state=obs.proprio,
        )
        targets = model.to_robot_units(model.predict(inputs))
        actions = np.asarray(targets, dtype=np.float32)
        return actions[None, :] if actions.ndim == 1 else actions

    return PolicyAdapter(
        identity=api.PolicyIdentity(
            system_id=model.name,
            checkpoint_sha256=model.checkpoint_sha256,
            config_sha256=model.config_sha256,
            action_spec=ACTION_SPEC,
            consumes_tactile=True,
            supports_structural_absence=False,
        ),
        begin=model.reset,
        predict=predict,
        advance=model.commit,
        cancel=model.abort,
        release=lambda: None,  # ResourceScope already owns the model.
    )
```

Use the actual checkpoint and configuration SHA-256 digests. The demo's
identity describes a hand-written rule with no weights. For a different
action space, change `ACTION_SPEC` in your copy and pair it with a compatible
backend. A vision-dependent checkpoint needs real camera observations.

| Callback | Responsibility |
| --- | --- |
| `begin(context)` | Reset recurrent state, action buffers, RNGs and remote session state. Store the instruction. |
| `predict(observation)` | Run the checkpoint's input transforms and inference. Return the proposed action sequence. |
| `advance(execution)` | Update history from `execution.executed_actions` and `execution.delivered_observations`. Check `execution.terminal_signal`. |
| `cancel(reason_code)` | Discard pending state after an aborted episode. |
| `release()` | Release resources owned by the adapter. The engine closes resources registered with `scope.own` separately. |

For example, if a policy proposes eight actions and the task ends after
three, commit only the three executed actions and their observations.
Create a fresh adapter per factory call. Keep checkpoint weights and
preprocessing identical across conditions.

## Connect a simulator

Replace `CenteringBackend` with an implementation of
[`SimulationBackend`](../src/robotouch/model_support/closed_loop/interfaces.py).
Give it a `backend_id`, `action_spec` and `success_predicate_id`. Use the toy
backend as a working example of the synchronous case.

1. **Reset.** Apply the initial and exogenous seeds. Return `api.ResetReceipt`
   with the episode ID, both seeds, a hash of the actual initial simulator
   state, a native reset ID and integer `diagnostics["native_step_id"]`.
   Hash the state needed to reproduce the task. Exclude run-specific IDs and
   wall time from the state hash.
2. **Observe.** Return a clean `api.EvaluationRecord`. For synchronous
   paired RGB sensors, `api.optical_record` packs the images, sensor identities,
   per-finger phases, timestamp, cameras and proprioception. Use the actual
   calibration and measured contact phases.
3. **Execute.** Apply the requested targets in order. Return an
   `api.ExecutionBatch` with a clean `api.BackendTransition` for each executed
   action and an advancing native step ID. Stop at the first terminal signal.
   Preserve the task's own success predicate and failure semantics.
4. **Close.** Release the simulator and any owned connections even after
   partial initialization or an error.

The toy backend emits one clean observation per action at 60 Hz. A policy
query can issue multiple actions. If the source clock is faster than the
action clock, preserve the intermediate source observations using the
backend's supported sampling profile. See [sampling and buffer ownership](development.md#tactile-sampling-and-buffer-ownership).

### Compare matched episodes

For a real task, replace `make_spec()` in your copy. This example assumes
your project supplies a case containing the task's context, limits, chosen
fault manifest and optional rest bundle. Keep the final `compare` call and
use a fresh opaque ID for the second episode.

```python
from my_project.task import load_case, make_backend

def make_spec():
    case = load_case()
    return api.EpisodeSpec(
        context=case.context,
        limits=case.limits,
        backend_factory=make_backend,
        policy_factory=make_policy,
        fault=case.manifest,
        rest_references=case.rest_bundle,
    )
```

Both factories receive a `ResourceScope`. The backend always emits clean
sensor data. Supply the selected manifest to the engine and let it handle
delivery. Calling `TactileFault` on each image inside either adapter would
apply an extra intervention.

[`evaluate_pair`](../src/robotouch/sdk/evaluation.py) runs Clean first. It reuses the
task, instruction, seeds, action specification and budgets, then checks the
second reset against the Clean simulator state hash before inference.
Use distinct episode IDs that reveal no condition information. A matching
reset permits the two trajectories to diverge after the intervention.

## Interpret the pair

- `outcome` describes the native task outcome. Check `failure`,
  `cleanup_errors` and `cleanup_completed` before interpreting it.
  The example raises on execution, validation or cleanup errors.
- `query_count` counts policy queries. `action_count` counts executed actions.
  Their values may differ for chunked policies.
- `delivery_valid` reports the delivery check. Inspect
  `result.delivery.validation.metrics` when a fault report is present to
  understand exposure. A valid delivery alone cannot demonstrate neural
  input consumption or formal acceptance.
- For mismatched resets, check both seeds, external randomization and the
  reset hash. For a missing frame, inspect the declared input capabilities.
  For a shape error, check the action batch dimension and the action spec.

The demo illustrates one mechanism with synthetic images and a short window.
A benchmark group uses the same task and seed across Clean and all 14 faults.
For that workflow, use the [frozen protocol](noise-baseline.md), the task's
[rest and calibration inputs](data-format.md#required-inputs-by-operator)
and the [deployment guide](reproducible-deployment.md). Keep shortened demo
budgets and synthetic sensor identities out of reported benchmark runs.
