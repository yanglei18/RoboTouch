"""Adapt an existing predictor to the UniVTAC joint-position benchmark.

For an installed package, copy this template to examples/real_task/my_model_policy.py.
Set CHECKPOINT to your trained weights and use your package import in __init__.
For a standalone predictor, copy it beside inference.py and policy.pt instead.
Edit the three numbered sections below. See README.md here for the input contract.
"""

from pathlib import Path

import numpy as np

# 1. Identify and load your trained model. Change these to match your files.
TASK = "insert_hole"
MODEL_ID = "my-insertion-policy"
CHECKPOINT = Path(__file__).resolve().with_name("policy.pt")
SUPPORTS_MISSING_TOUCH = True  # This example assumes predict accepts None.


class MyPolicy:
    def __init__(self):
        from inference import load_policy  # Your project's inference module

        self.model = load_policy(CHECKPOINT)

    def predict(self, obs):
        # 2. Call your predictor. Use the same preprocessing as at deployment.
        # Touch is already perturbed. A missing finger arrives as None.
        left = obs.sensor("left").payload
        right = obs.sensor("right").payload
        if not SUPPORTS_MISSING_TOUCH and (left is None or right is None):
            raise ValueError("This policy requires both tactile images")

        prediction = self.model.predict(
            head=obs.vision["top"],
            wrist=obs.vision["wrist_l"],
            left=left,
            right=right,
            qpos=obs.proprio,
        )

        # 3. Decode to absolute targets in simulator units. Here the model
        # already returns an unbatched NumPy array, shape [8] or [H, 8].
        # Undo action normalization here if your model predicts scaled values.
        return np.asarray(prediction)
