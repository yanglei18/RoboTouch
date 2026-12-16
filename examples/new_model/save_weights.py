"""Write fixed teaching weights once. This script does not train the model."""

from pathlib import Path

import torch

from tiny_touch.inference import BalancePolicy


def main():
    destination = Path(__file__).resolve().with_name("policy.pt")
    model = BalancePolicy()
    with torch.no_grad():
        model.direction.weight.copy_(torch.tensor([[-1.0, 1.0]]))

    try:
        with destination.open("xb") as stream:
            torch.save(model.state_dict(), stream)
    except FileExistsError:
        print(f"Keeping existing checkpoint at {destination}")
    else:
        print(f"Saved example checkpoint to {destination}")


if __name__ == "__main__":
    main()
