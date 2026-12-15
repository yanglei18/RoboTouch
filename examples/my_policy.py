"""One-file CPU example. Run: robotouch evaluate --model examples/my_policy.py

This synthetic task has two 64 x 64 fingertip images and no cameras.
See examples/real_task/README.md for a trained model in UniVTAC.
"""

import numpy as np

TASK = "demo_contact"
MODEL_ID = "balance-fingertips"
SUPPORTS_MISSING_TOUCH = True


class MyPolicy:
    def predict(self, obs):
        """Balance the two pads. Hold position if either reading is missing."""
        target = obs.proprio.copy()
        left = obs.sensor("left").payload
        right = obs.sensor("right").payload
        if left is not None and right is not None:
            target[0] -= 0.125 * np.sign(left.mean() - right.mean())
        return target
