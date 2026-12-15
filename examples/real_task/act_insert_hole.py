"""Compatibility entry point for the Insert Hole UniVTAC ACT walkthrough."""

from pathlib import Path
from runpy import run_path

TASK = "insert_hole"

# Re-read the selected config on every SDK load, even within one Python process.
_model = run_path(str(Path(__file__).with_name("act_univtac.py")))
if _model["TASK"] != TASK:
    raise ValueError("This example needs the Insert Hole UniVTAC ACT checkpoint")

make_policy = _model["make_policy"]
