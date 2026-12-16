# Connect a PyTorch model from start to finish

This folder plays the role of a separate model repository. It contains
a small controller, its Python package and the code that generates its
weights. Only [robotouch_policy.py](robotouch_policy.py) needs to know how
RoboTouch delivers observations.

## Install and run

Start at the **RoboTouch repository root** on Linux or macOS with Python
3.10–3.12. Use a fresh environment for this example.

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -e .
python -m pip install -e ./examples/new_model
python examples/new_model/save_weights.py
robotouch evaluate --model examples/new_model/robotouch_policy.py --output robotouch-output/first-run
```

The first install gives you the `robotouch` command. The second installs
the `tiny_touch` package and its dependencies, including PyTorch.
[save_weights.py](save_weights.py) creates `examples/new_model/policy.pt`
using fixed weights `[-1, 1]`. It leaves an existing file untouched.
This is a teaching controller for synthetic contact.

Open `robotouch-output/first-run/report.html`. On a remote machine add
`--no-open` and copy the report folder to your laptop. To run again,
choose a fresh output directory or omit `--output` and its value.

## What calls what?

1. The CLI imports the Python file named by `--model`. It reads `TASK` to
   select the environment and `CHECKPOINT` to identify the weights.
2. For each condition, it creates a fresh `MyPolicy()`. The constructor calls
   [`load_policy`](tiny_touch/inference.py) from the installed package.
3. For every query, RoboTouch calls `MyPolicy.predict(obs)`. The adapter
   extracts the two delivered images and the current joint positions.
   The model reads both images and returns eight joint targets.
4. The simulator executes the action. Its updated contact produces the next
   pair of fingertip images. The report pairs all 15 conditions by seed.

### The model side

The loader creates the architecture used to save the weights. Here is
the implementation from [inference.py](tiny_touch/inference.py).

```python
def load_policy(checkpoint: Path) -> BalancePolicy:
    weights = torch.load(checkpoint, map_location="cpu", weights_only=True)
    policy = BalancePolicy()
    policy.load_state_dict(weights, strict=True)
    return policy.eval()
```

`BalancePolicy.predict` computes mean brightness for each image. The
linear layer subtracts the left mean from the right. Its sign determines
which way the first joint moves. If either image is absent, the policy
holds its position.

### The adapter side

The [adapter](robotouch_policy.py) calls the same function you could
call in an ordinary Python script. After installing the model and creating
the weights, you can use the predictor independently.

```python
from pathlib import Path

import numpy as np
from tiny_touch.inference import load_policy

policy = load_policy(Path("examples/new_model/policy.pt"))
left = np.full((64, 64, 3), 200, dtype=np.uint8)
right = np.full_like(left, 100)
qpos = np.zeros(8, dtype=np.float32)
target = policy.predict(left=left, right=right, qpos=qpos)
print(target[0])  # -0.125
```

In the closed loop, the simulator supplies those arrays and RoboTouch
applies the selected fault before calling your adapter. There is no need
to inject noise in the predictor.

## Replace the example with your own model

Keep your architecture, trained weights, preprocessing and action decoder.
Install your project in the same environment as RoboTouch. Change the
loader import and the call in `MyPolicy.__init__`. Map observation fields
to your inference arguments inside `predict`.

The synthetic task has no head or wrist cameras. For a trained manipulation
policy, use the [UniVTAC adapter](../real_task/new_policy.py) and
[follow the Insert Hole walkthrough](../real_task/README.md#install-your-model).
It shows how to use the cameras, tactile streams and gripper command.
