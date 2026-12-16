# Tactile fault atlas

[Project home](../../README.md) · [Observation availability](#observation-availability) · [Signal fidelity](#signal-fidelity) · [Temporal integrity](#temporal-integrity) · [Contextual consistency](#contextual-consistency)

## Reading the replay

[Watch the synchronized overview](../../README.md) · [Full-speed MP4](../figures/faults.mp4) · [Frame 75](../figures/faults-still.webp)

In *Put Bottle in Shelf*, the top row shows the head camera, wrist camera
and both clean fingertips. Each tile below shows what the **right tactile
channel** would receive under one fault at the same instant. For C1, look
at the clean **left** fingertip to find the source of the image.

- **Green ticks under A1 and A2** mark frames where a sample arrives.
  A white cursor marks the current time. “No sample” represents an absent
  payload.
- **Amber bars under T1–T3** span the time between the source frame and
  delivery. Watch the left end of the bar. It advances under latency and
  stays fixed while a sample is held.

The MP4 contains all 255 frames of an offline replay of UniVTAC episode 0
at 60 Hz. The README animation shows every other frame at 15 fps for
half-speed playback. The clock and bars use the original timestamps.
All views follow a single recorded trajectory. To measure how a policy
responds to a fault, [evaluate your model](../../README.md#evaluate-your-model).

In the stills below, each pair shows the **right channel** at one instant.
Read from the clean image on the left to the delivered input on the right.
Each row uses a frame chosen to illustrate that fault.

## Observation availability

**Did a sample arrive?** Both examples look identical at frame 1. Later
frames tell you which fault occurred. The dark panel in the viewer marks
an absent sample. The text on it never reaches the policy.

| Clean → delivered | What to look for |
| --- | --- |
| ![A1, frame 1. The right sample is missing.](../figures/atlas/A1.webp) | **A1 · Stream absence**<br>After the initial clean frame, neither fingertip delivers another sample in this clip. |
| ![A2, frame 1. The right sample is also missing.](../figures/atlas/A2.webp) | **A2 · Frame erasure**<br>Short bursts of valid samples interrupt the gaps. Frames 154–156 get through, then both streams go missing again at 157. |

## Signal fidelity

**What survived contact?** Follow the rows of black markers. The grid can
fade, bend, disappear behind an artifact or retain a trace of a previous
grasp. Compare F2 and F4 in particular. A weak response still carries
some information about the surface.

| Clean → delivered | What to look for |
| --- | --- |
| ![F1 at 147. The entire surface darkens.](../figures/atlas/F1.webp) | **F1 · Global response drift**<br>At frame 147, the response has dimmed across the entire pad. Markers are still faintly visible. |
| ![F2 at 75. Markers fade toward the center.](../figures/atlas/F2.webp) | **F2 · Spatial sensitivity attenuation**<br>At frame 75, the center loses contrast while the outer rows remain visible. |
| ![F3 at 145. A magenta band crosses the marker grid.](../figures/atlas/F3.webp) | **F3 · Persistent surface artifact**<br>At frame 145, a colored band covers the middle rows. The artifact stays anchored to the sensor surface as contact moves. |
| ![F4 at 241. A black region covers most of the image.](../figures/atlas/F4.webp) | **F4 · Local nonresponsive patch**<br>At frame 241, only a narrow border responds. A full image arrives, including the black pixels in the patch. |
| ![F5 at 108. The marker grid bends and stretches.](../figures/atlas/F5.webp) | **F5 · Contact shape distortion**<br>At frame 108, the markers stretch into ellipses and the rows curve around the center. |
| ![F6 at 244. Offset copies of earlier markers overlap the current ones.](../figures/atlas/F6.webp) | **F6 · Residual imprint**<br>At frame 244, earlier contact patterns overlap the current marker positions. The offset copies reveal the history of motion. |
| ![F7 at 75. Saturation hides marker detail across the pad.](../figures/atlas/F7.webp) | **F7 · High-load saturation**<br>Compare this with F2 at the same frame, 75. The colors remain, but almost the entire marker grid vanishes during contact. |

## Temporal integrity

**How old is the contact?** At delivery frame 163 under T3, the left finger
reports the current contact. The right reports frame 55. Both images look
plausible, yet they describe contacts **1.8 seconds apart** at 60 Hz.

| Clean → delivered | What to look for |
| --- | --- |
| ![T1 at 160. An older contact pattern reaches the policy.](../figures/atlas/T1.webp) | **T1 · Fixed latency**<br>At frame 160 both fingers deliver frame 57. The source keeps advancing as the delayed stream plays. |
| ![T2 at 56. The initial frame is still on display.](../figures/atlas/T2.webp) | **T2 · Sample and hold**<br>At frame 56 both fingers still show frame 0. A later hold repeats frame 144. |
| ![T3 at 163. The right fingertip shows frame 55.](../figures/atlas/T3.webp) | **T3 · Cross-sensor skew**<br>Only the right stream lags. Compare the two source indices to detect the mismatch. |

### Read the source frames

The replay records which sample reached each finger at every tick. Each
cell below gives **left / right** source indices at the same delivery time.

| Delivery frame | Clean | T1 · Delayed | T2 · Held | T3 · Skewed |
| ---: | ---: | ---: | ---: | ---: |
| 160 | 160 / 160 | 57 / 57 | 144 / 144 | 160 / 48 |
| 161 | 161 / 161 | 60 / 60 | 144 / 144 | 161 / 51 |
| 162 | 162 / 162 | 63 / 63 | 144 / 144 | 162 / 53 |
| 163 | 163 / 163 | 66 / 66 | 144 / 144 | **163 / 55** |

These indices belong to this recording. For a different sensor rate,
compare [elapsed time](../noise-baseline.md) instead of frame counts.

## Contextual consistency

**Does the image belong here?** In C1, a clean image arrives at the wrong
finger. In C2, the finger is correct but the coordinates shift.

| Clean → delivered | What to look for |
| --- | --- |
| ![C1 at 57. The right channel receives the other finger’s marker pattern.](../figures/atlas/C1.webp) | **C1 · Sensor identity swap**<br>At frame 57, the right channel receives the left image. Compare the slope of the marker rows. |
| ![C2 at 234. A shifted, rotated grid leaves an exposed margin.](../figures/atlas/C2.webp) | **C2 · Frame misregistration**<br>At frame 234, the grid shifts to the right and rotates. The exposed margin is easiest to see on the left edge. |

## Try it on a sequence

After [installation](../../README.md#quick-start), open a synthetic example
of cross-sensor skew. Step through adjacent frames and compare the source
time printed under each delivered image.

```sh
robotouch visualize --fault T3 --output previews/t3.html
```

Open **`previews/t3.html`** in a browser. Watch the left pad advance while
the right pad shows an earlier sample. Use **Next difference** to jump
to the next change in pixels, source or availability. The top time is
delivery time. Each caption shows when and where its image originated.

This synthetic preview holds the joint still for 601 observations over
ten seconds. The page works offline and contains the images and controls.
Choose a new output filename for each preview. For the original stream,
use `--fault Clean`.

To generate the same kind of page in Python, pass a fault code and a path.

```python
from pathlib import Path
from robotouch.sdk.visualize import visualize

page = visualize("F4", Path("previews/f4.html"))
```

[Supply your own RGB pairs](images.md) · [Render all 14 videos](../../examples/preview/README.md) · [See the equations](mechanisms.md)

*Source · RoboTouch project gallery, UniVTAC simulation, `put_bottle_in_shelf`.
The 14 image pairs and frame indices come from the gallery's 60 Hz replay.
The [fault definitions](../benchmark.md#fault-definitions) map the report names
to the operators in the SDK.*
