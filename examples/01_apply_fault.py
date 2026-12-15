"""Inspect C1 routing on CPU. The inputs are synthetic RGB values."""

import numpy as np

from robotouch import TactileFault


def main():
    pair = np.empty((2, 32, 32, 3), dtype=np.uint8)
    pair[0] = (210, 40, 30)
    pair[1] = (20, 70, 180)
    swap = TactileFault("C1")
    for _ in range(2):
        delivered = swap(pair)
        print(f"Frame {delivered.index} | sources {delivered.sources}")
        print("Left pixel", delivered.left[0, 0], "Right pixel", delivered.right[0, 0])


if __name__ == "__main__":
    main()
