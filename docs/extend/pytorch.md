# Plug in a PyTorch policy

**Have a trained checkpoint?** Follow the [UniVTAC walkthrough](../../examples/real_task/README.md#connect-a-pytorch-checkpoint)
to connect your own model to UniVTAC. The CPU demo below uses a fixed
controller. Its `--checkpoint` flag accepts only that controller's weights.

## Try the interface on CPU

Run the [CPU example](../../examples/05_pytorch_policy.py)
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

Open `../torch-demo/report.html` and check [coverage and diagnostics](../guides/results.md).

## Replace the controller

For **UniVTAC**, copy [rgb_policy.py](../../examples/real_task/rgb_policy.py) to `../my_model/robotouch_policy.py` and add your model constructor as shown in the [guide](../../examples/real_task/README.md#connect-a-pytorch-checkpoint).
Its `bind_checkpoint` helper turns a network constructor and a raw
`state_dict` into the `make_policy(scope)` factory that the
[task binding](../../src/robotouch/sdk/_univtac.py) calls for each episode.

| What to match to your checkpoint | Where to adapt it |
| --- | --- |
| Architecture, trained weights, inference settings and device | [Your model entry point](../../examples/real_task/README.md#write-your-entry-point) |
| Camera views, tactile channel order, missing frames and normalization | `preprocess(obs, device)` |
| Output key, inverse normalization and action horizon | `decode(output)` |
| Language prompt or history across decisions | [Episode hooks](#weights-and-episode-state) on a fresh `TorchPolicy` |

The RGB example represents a missing fingertip with a black image. The
CPU example uses a presence mask. Choose the behavior your policy supports.
Both examples preserve the missing sample in the benchmark record.

For a [different task](../guides/README.md#use-your-own-model), pass your policy
factory as `model` and the corresponding simulator factory as `env` to
`Benchmark`. See the [policy interface](policy.md) for observation
fields, reset and executed-action feedback.

### Tensor conventions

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
even for 1,500 episodes. The CPU demo's `--checkpoint` option uses this path.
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
