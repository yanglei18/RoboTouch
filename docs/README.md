# Evaluate a policy with RoboTouch

**Want to see a complete integration?** [Install the example PyTorch model](../examples/new_model/README.md)
and follow one prediction from its weights to the simulator.

**Already have a trained model?** [Install your package and connect the adapter](../examples/real_task/README.md#install-your-model).
Then [run one starting state](../examples/real_task/README.md#evaluate) and
[read the results](../examples/real_task/README.md#read-your-results).
For a first look at what a fault does, follow the CPU walkthrough below.

## Why did the gripper move the wrong way?

Imagine a controller that tries to balance two fingertip readings.
In this example, the brighter pad represents more load, so the gripper
moves toward the dimmer pad. Now swap the two sensor labels. The images
still look plausible. What will the gripper do next?

This walkthrough follows one fault, **C1**, from the delivered image
to the next action and the final score.

## 1. Watch one decision change

After [installing RoboTouch](../README.md#quick-start), run this from the
repository root. The example uses a small synthetic task on CPU.

```bash
python examples/04_evaluate_policy.py
```

![The clean controller reaches zero. After the sensor swap, the first joint moves away from zero.](figures/centering.svg)

Read the first joint position from left to right. The goal is zero.

| Input | First move | Second move | Third move | Outcome |
|---|---:|---:|---:|---|
| Clean | 0.250 | 0.125 | 0.000 | Reached the goal |
| C1 · Left and right swapped | 0.250 | 0.375 | 0.500 | Missed the goal |

Both runs start at 0.375. The first observation is clean in both, so the
first actions agree. At the next observation, the controller sees the two
images in reverse order. It moves away from the goal. That action changes
the contact the robot feels on the following step.

The second run prints both `delivery_valid=True` and `task_failure`.
The first tells you the sensor swap worked. The second tells you the
robot missed the goal. Both facts matter when measuring robustness.

## 2. Find that fault in a full report

The [CPU quick start](../README.md#quick-start) uses a longer contact task
with the same steering rule. If you already ran it, open
`robotouch-output/first-run/report.html`. Otherwise, create it now.

```bash
robotouch evaluate --model examples/my_policy.py --output robotouch-output/first-run
```

Find **`C1-s5`**, the label for C1 at the default severity. Compare its
outcome with Clean. The three positions above belong to the short example only.

- **Matched 1/1** means all 15 outcomes from one starting state can be compared.
  The robot can fail a task and still produce a usable outcome.
- **Matched 0/1** means at least one outcome is unavailable or invalid.
  Open **Episode diagnostics** and find its row in `per_seed.csv` before
  interpreting the score.

To find both rows in the saved report, run this in Python from the repository root.

```python
import csv

with open("robotouch-output/first-run/per_seed.csv", newline="") as f:
    for row in csv.DictReader(f):
        if row["condition"] in {"Clean", "C1-s5"}:
            print(row["condition"], row["status"], row["outcome"])
```

[Read every report field](guides/results.md) · [Inspect a recorded rollout](guides/replay.md)

## 3. Try a policy you care about

**With a trained model.** Use the [one-file adapter](../README.md#evaluate-your-model).
Start with one seed to check the inputs and actions. Once all 15 conditions
produce usable outcomes, run the full task to estimate success rates.
If you want an existing model to start from, [try ACT on Insert Hole](../examples/real_task/README.md#check-one-seed-with-the-released-act-model).

**With tactile images alone.** [Feed your own RGB pairs](faults/images.md)
through C1 or [look through the 14 illustrated faults](faults/README.md).
You can see what a model would receive at each instant. To see how its
actions change, run it in a simulator.

---

### Reference

[Python and CLI](guides/README.md) · [Extend the code](extend/README.md) · [Run a batch](operations/README.md) · [Read the paper](benchmark.md) · [Rebuild archived tables](archive/README.md)
