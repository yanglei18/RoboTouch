# Connect FTP-1 or N0-TWAM to UniVTAC

Use [native_policies.py](native_policies.py) if you already have a model
server and a closed-loop runner. The two functions return a `ClosedLoopPolicy`.
They do not start a server or simulator. The single-file
[`--model` walkthrough](README.md) expects joint targets and a different API.

## Inspect the settings locally

With RoboTouch installed, run either command without weights or a GPU.
The output lists the identity fields, model parameters and required client factory.

```sh
robotouch model-config --model ftp1
robotouch model-config --model n0_twam
```

## Select the task and controller

| Policy | Tasks | Vision keys | State and commands |
| --- | --- | --- | --- |
| FTP-1 | `insert_hole`, `lift_bottle`, `pull_out_key`, `put_bottle_in_shelf` | `top` | QPOS8 at 120 Hz |
| FTP-1 | `insert_tube`, `lift_can` | `top`, `wrist_l` | QPOS8 at 120 Hz |
| N0-TWAM | All six above plus `grasp_classify` and `insert_HDMI` | `top`, `wrist_l` | Absolute EE8 at 60 Hz |

Both examples use live RGB images, left and right tactile images, and
`float32` proprioception of shape `(8,)`. **Check what the eight values mean.**
FTP-1 uses joint positions and returns one target per call. N0-TWAM uses
`[x, y, z, qw, qx, qy, qz, grip]`. Its adapter converts the server's
`(20, 2, 12)` tensor to 12 EE8 rows on the first call after reset and 24
thereafter. Let the adapter handle the first chunk.

## Build a policy in your runner

Import the helper from the repository root. Supply a `robotouch.api.PolicyIdentity`
from your deployment with the actual system ID, checkpoint and config SHA-256
values, `consumes_tactile=True` and `supports_structural_absence=False`.
Use the [recorded versions](../../docs/paper-model-versions.md) to match assets.

### FTP-1

Run the matching step 19999 checkpoint with its HPT assets, configuration and
normalization files. Use `ftp1_policy` for the worker and `qpos8_next_step` for
the action spec. Supply the ZMQ endpoint and the full
[expected worker metadata](../../src/robotouch/model_support/transport/ftp1.py)
from your trusted serving bundle. The helper selects the task prompt and cameras.

```python
from examples.real_task.native_policies import build_ftp1

policy = build_ftp1(
    ftp_identity, task_id="insert_hole", endpoint=worker_endpoint,
    expected_metadata=insert_hole_metadata,
)
```

### N0-TWAM

Use `ee8_absolute` and the official WebSocket service. Supply the pinned
checkout containing `n0_twam/utils` and the running server's host and port.
The shared checkpoint requires the matching task config, prompts and normalizer.
Verify those on the server separately. The helper selects the live simulator
color profile and expects the [fixed normalization](../../docs/n0-input-normalization.md)
on the server.

```python
from pathlib import Path
from examples.real_task.native_policies import build_n0_twam

policy = build_n0_twam(
    n0_identity, source_root=Path(checkout), host=server_host, port=server_port,
)
```

Pass the policy to your [closed-loop runner](../../src/robotouch/model_support/closed_loop/interfaces.py).
It must reset the policy, execute each inferred plan and commit the actual
execution before requesting the next plan. Construction alone does not check
server connectivity.

For a full evaluation, prepare the [external assets](../../docs/external-assets.md)
and [execution bundle](../../docs/paper-reproduction.md#gpu-evaluation-with-an-independent-execution-bundle).
Keep the [frozen S5 manifests](../../docs/noise-baseline.md) at 60 Hz for
N0-TWAM and use the approved 120 Hz manifests directly for FTP-1.
