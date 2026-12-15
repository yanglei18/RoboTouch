# Plug in a PyTorch policy

After installing RoboTouch, run the [CPU example](../examples/05_pytorch_policy.py)
from the repository root. Only PyTorch users need the extra dependency.

```sh
python -m pip install -e '.[torch]'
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

Replace `CenteringModel`, `preprocess` and `make_identity` with your
own implementations. Use a backend matching
your observation and action spaces. See the [backend guide](policy-adapter.md).

For example, a model trained on fingertips in left/right order with RGB in
[0, 1], raw joint positions and absolute action outputs could use the following
adapter. This version requires both sensors.

```python
from pathlib import Path

import torch

from robotouch import Benchmark, TorchPolicy, api
from my_project import MyModel, make_backend  # Your architecture and backend factory.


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


def make_identity(digest):
    return api.PolicyIdentity(
        system_id="my-model-v1",
        checkpoint_sha256=digest,
        config_sha256=api.canonical_hash({
            "architecture": "MyModel-v1", "slots": ["left", "right"],
            "rgb_scale": 255, "state": "raw", "output": "qpos8_next_step",
            "device": "cpu", "output_key": "actions",
        }),
        action_spec="qpos8_next_step",
        consumes_tactile=True,
        supports_structural_absence=False,
    )


factory = TorchPolicy.from_checkpoint(
    Path("weights.pt"), model_factory=MyModel, identity=make_identity,
    preprocess=preprocess, postprocess=lambda output: output["actions"],
)
benchmark = Benchmark(
    model=factory, env=make_backend, task="insert_hole",
    assets=Path("assets/insert_hole"),
    instruction="Insert the peg into the hole.",
    action_spec="qpos8_next_step",
)
results = benchmark.evaluate(output_dir=Path("../insert-hole-run"))
```

Supply the exact instruction used by your task, its `protocol.json` and
`rest-reference.json` in the assets directory, and a `make_backend(scope)`
that returns a fresh simulator adapter. If your model supports missing
fingertips, implement its trained missing-input handling and declare that
capability in the identity.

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
`TorchPolicy.from_checkpoint` reads, hashes and decodes it once per factory,
even for 1,500 episodes. The example's `--checkpoint` option uses this path.
The factory keeps CPU weights alive until you release all references to it,
including the benchmark. Recreate it to pick up a different file. Each call
constructs a new model and strictly loads a private copy, so budget CPU
memory for the cached weights, temporary copy and model. Use stateless
preprocessing and decoding functions with this helper.

For custom per-episode hooks, build a fresh `TorchPolicy` directly.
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
