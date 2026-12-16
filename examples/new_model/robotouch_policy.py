"""Connect the installed tiny_touch package to RoboTouch's CPU task."""

from pathlib import Path

from tiny_touch.inference import load_policy

TASK = "demo_contact"
MODEL_ID = "tiny-touch"
CHECKPOINT = Path(__file__).resolve().with_name("policy.pt")
SUPPORTS_MISSING_TOUCH = True


class MyPolicy:
    def __init__(self):
        # A fresh model for each condition. Reuse it across queries.
        self.model = load_policy(CHECKPOINT)

    def predict(self, obs):
        # The synthetic task has two tactile pads and no camera images.
        if obs.vision:
            raise ValueError("Use this teaching policy only with demo_contact")
        return self.model.predict(
            left=obs.sensor("left").payload,
            right=obs.sensor("right").payload,
            qpos=obs.proprio,
        )
