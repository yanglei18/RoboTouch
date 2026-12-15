# Plug in a PyTorch policy

After installing RoboTouch, run the [CPU example](../examples/05_pytorch_policy.py)
from the repository root. Only PyTorch users need the extra dependency.

```sh
python -m pip install torch
python examples/05_pytorch_policy.py
```

The example calls `evaluate_pair` with a fresh controller for Clean and C1.
Its synthetic backend provides two 32 × 32 RGB fingertips and eight joint
positions at 60 Hz, with no cameras. The controller moves the first joint
according to the difference in brightness. If either image is absent, its
presence mask tells the controller to hold position. This is a wiring example
with a fixed rule and no trained weights.

To use the same factory for all 15 conditions, run the following command
with a fresh output path. The longer synthetic task includes the onset of
contact, a moving pressure pattern and release.

```sh
python examples/05_pytorch_policy.py --all-conditions ../torch-demo
```

Open `../torch-demo/report.html` and check [coverage and diagnostics](result-export.md).
For real tasks, pass the factory to [`BenchmarkTask`](evaluate-all.md) with
your simulator, protocol and rest reference.

## Replace the controller

Copy the example and replace `CenteringModel`, `preprocess` and the identity
in `make_policy`. Keep the factory signature so the same code works with
`policy_factory=partial(make_policy, checkpoint=path)`. Use a backend matching
your observation and action spaces. See the [backend guide](policy-adapter.md).

For example, a model trained on fingertips in left/right order with RGB in
[0, 1], raw joint positions and absolute action outputs could use the following
adapter. This version requires both sensors.

```python
def preprocess(obs, device):
    images = []
    for name in ("left", "right"):
        image = obs.sensor(name).payload
        if image is None:
            raise ValueError(f"Missing required sensor {name}")
        images.append(torch.tensor(image, device=device).permute(2, 0, 1))
    return {
        "rgb": torch.stack(images)[None].float() / 255,  # [1, 2, 3, H, W]
        "state": torch.tensor(obs.proprio, device=device, dtype=torch.float32)[None],
    }


def make_policy(scope, *, checkpoint):
    model = MyModel()  # Import your architecture in the example.
    digest = TorchPolicy.load_state_dict(model, checkpoint)
    return TorchPolicy(
        model,
        identity=api.PolicyIdentity(
            system_id="my-model-v1",
            checkpoint_sha256=digest,
            config_sha256=api.canonical_hash({
                "architecture": "MyModel-v1", "slots": ["left", "right"],
                "rgb_scale": 255, "state": "raw", "output": "qpos8_next_step",
            }),
            action_spec="qpos8_next_step",
            consumes_tactile=True,
            supports_structural_absence=False,
        ),
        device="cpu",
        preprocess=preprocess,
        postprocess=lambda output: output["actions"],
        batched=True,
    )
```

The adapter moves the module to `device`, calls `eval()`, and runs
`preprocess(obs, device)`, `model(inputs)` and optional `postprocess(output)`
under `torch.inference_mode()`. The module receives one argument. For a
multi-argument model, wrap it in a module whose `forward` unpacks the inputs.
Build tensors on the supplied device from delivered observations only. Treat
incoming arrays as read-only. Preserve your training-time transforms and
missing-input behavior. Never recover an absent sensor from a clean frame.

| Output convention | Single target | Chunk of H targets |
| --- | --- | --- |
| `batched=True` (default) | `[1, 8]` | `[1, H, 8]` |
| `batched=False` | `[8]` | `[H, 8]` |

Return a finite floating tensor with H ≥ 1. Omit `postprocess` if the module
already returns the correct tensor. Otherwise extract, denormalize and convert
to the declared absolute action space there. The adapter converts the result
to CPU float32 and attaches the observation step to the action plan.
The episode context, backend and policy must agree on the action specification.

## Weights and episode state

Use a trusted raw `torch.save(model.state_dict(), path)` checkpoint.
`TorchPolicy.load_state_dict` reads the file into memory, loads on CPU with
`weights_only=True` and `strict=True`, and returns the SHA-256 of those bytes.
For the unmodified demo, `--checkpoint PATH` expects only a scalar buffer named
`step`. Without a file the demo hashes its built-in scalar value. For your own
model, hash the actual architecture settings, preprocessing, normalization,
decoding and other inference settings in `config_sha256`. Keep the checkpoint
and settings fixed across conditions.

For stateful policies pass bound methods as optional constructor arguments.

| Hook | Responsibility |
| --- | --- |
| `on_reset(context)` | Clear history and read the episode instruction. |
| `on_commit(execution)` | Advance using `executed_actions` and `delivered_observations`. A terminal step can truncate a chunk. |
| `on_abort(reason_code)` | Discard pending predictions. |
| `on_close()` | Release resources owned by the policy. |

Inspect failures, cleanup and delivery validity separately from the task
outcome. Local synthetic runs do not establish benchmark acceptance.
