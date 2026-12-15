"""Observe F6 after release on a synthetic pair of fingertips at 120 Hz."""

import numpy as np

from robotactile.kernel.fixtures import (
    make_synthetic_episode,
    make_synthetic_rest_references,
)
from robtouch import TactileFault


def main():
    rest = make_synthetic_rest_references()
    history = TactileFault("F6", fps=120, rest=rest)
    baseline = rest.payload_for("left").astype(np.float32)
    print("Frame    Left phase           Clean vs rest    Delivered vs rest")
    for sample in make_synthetic_episode(length=121):
        pair = np.stack([sample.observation.sensor(s).payload for s in ("left", "right")])
        delivered = history(pair)
        if delivered.index <= 10 or delivered.index % 30 == 0:
            phase = sample.provenance_for("left").phase.value
            clean_delta = np.abs(pair[0] - baseline).mean()
            delivered_delta = np.abs(delivered.left - baseline).mean()
            print(f"{delivered.index:5}    {phase:20} {clean_delta:12.3f} {delivered_delta:20.3f}")


if __name__ == "__main__":
    main()
