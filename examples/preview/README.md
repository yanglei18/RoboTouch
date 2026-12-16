# Visualize tactile faults on a CPU

Use the gallery to see how a fault changes **the same fingertip sequence**
over time. The default sequence includes contact, motion and release.
You can generate it without a checkpoint, simulator or GPU.
For individual arrays or a sequence without video encoding, start with
[the array interface](../../docs/faults/images.md).

## Render the gallery

From the repository root, install the preview dependencies in a Python 3.10+
environment. Make FFmpeg available on your PATH, pass `--ffmpeg /path/to/ffmpeg`
or install `imageio-ffmpeg` in the same environment.

```sh
python -m pip install -e '.[preview]'
python examples/preview/render_dynamic_noise.py --output ../robotouch-gallery
```

Choose a new or empty directory. Open **`../robotouch-gallery/index.html`**
in a browser. For a single video, open `all14-overview.mp4`. The gallery
also writes individual videos and a `provenance.json` record of the source,
template, clock and seed.

## What to look for

Use Clean as a reference. Start with one finger and follow it through contact
and release. Then compare the two fingers at the same delivery time.

| Compare | Look for | What it illustrates |
| --- | --- | --- |
| A1 vs A2 | Continuous absence vs bursts of missing frames | A black preview panel denotes a missing payload. |
| F3 vs F6 | A mark tied to the surface vs a trace that follows earlier contact | Watch the interval immediately after release. |
| T2 vs T3 | A repeated source frame vs different source times on the two fingers | A plausible image can be stale. |
| Clean vs C1 | Left and right contact patterns exchange destinations | Sensor identity can change while the pixels remain intact. |

The gallery uses the [default RoboTouch protocol](../../docs/noise-baseline.md)
and operator seed 17. The kernel processes 601 consecutive frames at 60 Hz.
Frame zero stays clean and the active window starts at index one.
The gallery displays every third frame at 20 fps. Changing `--display-stride`
affects visualization only. Preview rest images and spatial calibration are
synthetic. Read [the method guide](../../docs/benchmark.md) for the formal
task settings and [the baseline guide](../../docs/noise-baseline.md) for 120 Hz.

## Supply your own RGB sequence

For a quick visual comparison, pass a NumPy archive with these four arrays.
For the default window, use `N = 601`.

| Key | Shape | Meaning |
| --- | --- | --- |
| `tactile_rgb` | `[N, 2, H, W, 3]` | RGB frames in left, right order. Use uint8 for the preview. |
| `rest_rgb` | `[H, W, 3]` | A single no-contact reference shared by both preview slots |
| `source_time_s` | `[N]` | Source timestamps in seconds, spaced at 1/60 s |
| `contact_active` | `[N]` | Boolean contact flag shared by both slots at each sample |

The synthetic gallery writes a compatible example at
`../robotouch-gallery/source.npz`. Replace the input path below with your
own archive when ready.

```sh
python examples/preview/render_dynamic_noise.py \
  --source-npz ../robotouch-gallery/source.npz \
  --output ../robtouch-replay
```

This path uses synthetic calibration. For a native UniVTAC/Taxim recording,
use `--recorded-source` with matching `--source-receipt` and
`--calibration-evidence` instead. That path replays a recorded prefix with a
counterfactual rest reference. The [loader](render_dynamic_noise.py) defines
the required fields. Changing `--source-hz` alone cannot convert a protocol.

## Compare offline recordings

For the default gallery, omit both protocol flags. The built-in reference
covers F3, T1 and T3. The F3 mask video uses a separate synthetic motion
example unless recorded replay is selected.

For historical playback, pass a [template](../protocols/README.md#historical-templates)
to `--comparison-contract` to compare it against the default, or to `--contract`
to replay it directly. The gallery records the exact protocol identities and
hashes in `provenance.json`.

In offline replay, actions cannot change the next observation. To study
that feedback, [connect a policy and simulator](../../docs/extend/engine.md#run-one-closed-loop-episode)
and record which inputs the policy actually consumed.
