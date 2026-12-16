# Working with fingertip RGB

Use `TactileFault` to see exactly what a policy would receive from a pair
of fingertip cameras. Supply both images at each sensor tick. RoboTouch
loads the [default protocol](../noise-baseline.md) automatically.

## Swap two fingertip images

Here the left image is black and the right one is white. C1 swaps them
after the clean first frame, so the mean of the left image goes from 0 to 255.

```python
import numpy as np
from robotouch import TactileFault

left = np.zeros((64, 64, 3), dtype=np.uint8)
right = np.full_like(left, 255)
pair = np.stack([left, right])  # [2, H, W, 3], RGB

swap = TactileFault("C1", fps=60)
first = swap(pair)
second = swap(pair)
print(first.left.mean(), second.left.mean())  # 0.0 255.0
```

Replace `left` and `right` with a new pair for every sensor tick. Call
`swap.reset()` when you start a new episode.

## Feed a sequence

```python
from robotouch import TactileFault

def inspect_skew(sequence):
    skew = TactileFault("T3", fps=60, seed=17)
    for pair in sequence:
        delivered = skew(pair)
        print(delivered.index, delivered.source_indices)
        yield delivered.rgb
```

Pass a NumPy array of shape `[N, 2, H, W, 3]` or an iterator of pairs.
For T3, the left fingertip advances with each tick while the right uses
an older sample. The first sample can repeat until enough history exists.

| Input | Contract |
| --- | --- |
| One frame | NumPy `uint8`, shape `[2,H,W,3]`, RGB channels, left then right. Use `np.stack([left, right])` for two separate images. |
| Sampling | Supply every source tick once, starting at index zero, including ticks between model queries. Keep resolution fixed within the episode. |
| `fps` | Integer tactile frequency, 60 by default or 120. Choose the sensor cadence independently of the action rate. |
| `fault` | `Clean`, `A1`–`A2`, `F1`–`F7`, `T1`–`T3` or `C1`–`C2`. |
| `severity`, `seed` | The reference accepts S5 only. The nonnegative operator seed defaults to 17. Task reset seeds belong to the evaluator. |
| `active_frames` | Number of samples after frame zero. Defaults to ten seconds at the selected cadence. A 120 Hz window requires an even count. Use a feasible duration for the selected event schedule. |

The first frame is clean. With the default 60 Hz window, a complete input
has 601 frames. A short input observes a prefix of the planned schedule.
If the active window is exhausted, call `reset()` for a new episode. Reset
clears temporal buffers and contact history and preserves the seed. Make
a separate instance per concurrent stream.

### From a tensor

If your application already has a PyTorch tensor with shape `[2,3,H,W]`
in RGB byte format, convert it explicitly before delivery.

```python
from robotouch import TactileFault

skew = TactileFault("T3", fps=60)
for tensor in tactile_stream:
    pair = tensor.detach().cpu().permute(0, 2, 3, 1).contiguous().numpy()
    frame = skew(pair)
    print(frame.index, frame.source_indices)
```

This is a CPU NumPy interface. Start with raw sensor RGB before normalization.
A model tensor in normalized floating point needs the original sensor data
or an explicit, documented inverse transform. A single finger cannot establish
the other finger's reading. Use the [record API](../extend/engine.md#apply-a-fault-to-an-observation-stream)
when real timestamps, source identities and model input evidence are required.

## Required inputs by operator

| Operator | Extra inputs |
| --- | --- |
| Clean, A1, A2, F4, T1, T2, T3, C1 | RGB pair only |
| F1, F6, C2 | `rest` |
| F2, F5, F7 | `rest` and per-frame `phases` |
| F3 | `rest`, per-frame `phases` and `spatial_calibration` |

**Rest images.** Pass a `RestReferenceBundle` with verified no-contact
references for the two sensors. The native shape and calibration must match
the stream. Filling the bundle with arbitrary zeros would change the optical
response. The [F6 example](../../examples/02_dynamic_sequence.py) uses a
synthetic pair and matching synthetic references for demonstration.

For a stored canonical rest bundle, load its serialized object using the
existing archive reader. Supply only the rest object as `document`.

```python
from robotouch.observation_archive import rest_reference_from_dict
from robotouch import TactileFault

rest = rest_reference_from_dict(document)
memory = TactileFault("F6", rest=rest, fps=120)
```

**Contact phase.** Pass a left and a right phase on every tick, including
frame zero, for the operators that use contact. The accepted values are
`free`, `contact_onset`, `sustained_contact` and `release`. The example
below assumes the evaluator observed onset on the left and no contact on
the right. Use actual per-frame values in a recording.

```python
from robotouch import ContactPhase, TactileFault

distortion = TactileFault("F5", rest=rest)
distortion(first_pair, phases=("free", "free"))
frame = distortion(next_pair, phases=(ContactPhase.ONSET, ContactPhase.FREE))
```

**Spatial calibration.** For F3, supply the task's frozen spatial
calibration mapping, including its source hash and both slots, unchanged.
The compiler validates the mapping. Do not estimate it from the episode
being evaluated.

## Read the output

| Field of `DeliveredFrame` | Meaning |
| --- | --- |
| `index` | Delivery tick, starting at zero |
| `left`, `right` | Delivered RGB for each slot, or `None` for an absent sample |
| `rgb` | Stacked array in the input layout, or `None` when either slot is missing |
| `sources` | Original sensor IDs in left, right delivery order. Missing slots have no source. |
| `source_indices` | Original sample indices for each slot. Compare these with `index` to inspect delay. |

A1 and A2 preserve missing data. A model adapter handles zero filling only
if required by its own contract. Keep source IDs and timing diagnostics out
of policy inputs. They exist to help the evaluator understand the fault.

## Move to a closed loop

The array interface constructs an offline sample clock and preview identities.
It requires complete source pairs. It cannot recover dropped source samples
or establish which neural inputs were consumed. Its `manifest` property
exposes the selected preview parameters. At 120 Hz the compiler derives
the schedule from the original 60 Hz event draws. For F6, see the
[recorded recovery constants](../benchmark.md#report-and-archive).

For a policy run, supply the original task manifest to the
[episode engine](../extend/policy.md). Keep the backend clean so the engine
applies the fault only once. Formal batch preparation follows the
[frozen protocol](../noise-baseline.md) and retains its own evidence checks.
