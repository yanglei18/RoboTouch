# Inspect a tactile fault offline

Choose a fresh HTML path and open the resulting file in a browser.

```sh
robotouch visualize --fault F4 --output previews/f4.html
```

The page contains all images and controls. It works without a network
connection or extra Python imaging packages. The command leaves the browser
closed and refuses to overwrite existing files.

The same helper is available in Python.

```python
from pathlib import Path
from robotouch.sdk.visualize import visualize

page = visualize("F4", Path("previews/f4-python.html"))
```

The preview holds the synthetic simulator at its initial joint position while
contact moves across the pads and releases. It passes every tick, including
tick zero, through `TactileFault` with the demo rest images, calibration and
contact phases. The full ten seconds at 60 Hz contain 601 paired observations.

- Drag the slider or use **Previous** and **Next** to inspect a single tick.
  The top timestamp is delivery time.
- Compare clean images and their contact phases in the top row with delivered
  images in the bottom row. Delivered captions identify the source pad, tick
  and time. **Absent** means no payload was delivered.
- The page starts at the first difference, or tick zero if all frames match.
  **Next difference** visits ticks where pixels, presence or source mapping
  differ from the clean pair. It wraps at the end.

Use `--fault Clean` to inspect the original stream. This is a synthetic
operator preview. It does not run a policy, validate activation or measure
task success.
