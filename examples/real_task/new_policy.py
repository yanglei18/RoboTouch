"""Adapt an existing predictor to the UniVTAC joint-position benchmark.

Copy this file beside your own inference.py and policy.pt. Edit the three
numbered sections below. RoboTouch loads this file with --model and creates
a fresh MyPolicy for each condition. See README.md in examples/real_task.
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
