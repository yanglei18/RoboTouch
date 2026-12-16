# Record and compare replays

After [setting up ACT](../../README.md), run one starting state with recording enabled.
Install Pillow in the evaluation environment. For MP4 export, use FFmpeg on
your `PATH` or install `imageio-ffmpeg` as shown here. Without FFmpeg, JPEG
frames and playback in the browser still work.

```bash
python -m pip install 'Pillow>=10,<13' imageio-ffmpeg
python scripts/run_act.py --task insert_hole --record --output run-a
```

For [your own policy](../../examples/real_task/README.md#write-your-entry-point), use the same flag. Add `--no-open` on a server to
save the report without launching a browser.

```bash
robotouch evaluate --model examples/real_task/my_model_policy.py --first-group --record --no-open --output run-b
```

Open `run-a/report.html` and follow the replay link, or open
`run-a/replay/index.html` directly. Keep the whole output folder together
when copying it. Each recorded episode includes synchronized six-panel
JPEG frames, `frames.js` and, when available, `replay.mp4`.
The Python result exposes `results.replay_path`. The six-file `results.export()`
summary deliberately leaves out the media.

## Read a frame

1. Select a condition. The first column shows the head (`top`) and wrist
   (`wrist_l`) RGB at the current simulation step. Each fingertip column
   shows the original observation above the delivered one on that same trajectory.
   A delayed fingertip can reference an earlier frame while the cameras stay current.
2. Click **First change** to find the first altered tactile observation.
   **First changed query** jumps to the first changed input passed to the policy.
   If the second button is disabled, the recorded queries show no changed input.
3. Use **Previous** and **Next** to inspect individual frames. Browser playback
   starts at quarter speed. The MP4 uses the sensor clock for regular recordings.
4. When opening the HTML file directly, **Open frame** and **Open MP4** open a
   separate tab so you keep your place. Right-click a link and choose **Save link
   as…** to save a copy. When served over HTTP, **Save frame** and **Save MP4**
   download the same files directly.

The action row marks the observation reached after each executed action.
One query can yield many actions, and several observations can arrive between
actions. The viewer uses the recorded step indices for these events.

## What gets recorded

Recording is off by default. With `--record`, RoboTouch saves every observation
in the first seed group of each task (Clean and all 14 faults). Running ACT
with `--full` or dropping `--first-group` for your policy evaluates the remaining
seeds without recording them. Exporting frames after each recorded episode
can take time and disk space. Use a fresh run without `--resume`, `--run-id`
or a job file `run_id`.

The viewer uses finalized observations before policy preprocessing. Only
query markers indicate a policy call. Each model decides which channels to
consume. The synthetic CPU demo has no camera images. The viewer labels
unavailable cameras and missing tactile payloads. An episode that failed
before trace finalization has no replay. Use the report for scored outcomes.
JPEG and MP4 are display copies. The recorder computes change markers from
the original records before compression.

## Python and comparison

Pass `record=True` to `suite.evaluate(...)` or `evaluate_all(...)`. To compare
two recorded runs, keep their folders alongside the comparison directory.

```python
import robotouch

robotouch.combine_replays(["run-a", "run-b"], output_dir="comparison")
```

Open `comparison/index.html`. Use trusted runs of the same evaluation mode.
The viewer references the original files, so move all three folders together
and preserve their relative paths. Switching policies keeps the closest
following timestamp where available. A shared seed does not imply identical
trajectories or camera frames.
