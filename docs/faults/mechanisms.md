# How the 14 tactile faults work

The [default protocol](../noise-baseline.md) pairs Clean with one fault per
episode at severity S5. Frame 0 is clean. The window opens at frame 1.
A contact-dependent fault may first change an image much later. See the
[fault atlas](README.md) for visual examples and the
[Python interface](images.md) for applying a fault to an RGB stream.

## Sensor clock

Use the interval between consecutive tactile observations. For a backend
that captures one observation per action, this interval in seconds is
`physics_steps_per_action / sim_hz`. A backend with an independent sensor
clock uses that clock instead. Query frequency, RPC latency and wall time
do not set the fault duration.

The table gives frame counts on the **60 Hz** grid. For example, six frames
of F1 take 0.1 s. ACT and FTP-1 use twelve frames at 120 Hz for the same
ramp. Use the [frozen sampling rules](../noise-baseline.md#sampling-at-60-hz-and-120-hz)
for the other grid. The streaming session checks the declared sensor cadence.
Keep a mismatched historical manifest separate from any corrected derivation.

## Schedules and spatial parameters

| Code | Default behavior at 60 Hz |
|---|---|
| F1 | RGB gain and offset, nonzero response and six-frame ramp. Low dwell 2–4 s, high dwell 0.5–1 s. |
| F2 | Core at raw rest, peripheral gain 0.005, peripheral expansion parameter 0.50, loading 0.20 s, recovery 1.25 s. Measure added area separately. |
| F3 | Fixed calibrated core with attached lobe of tangential width 0.65W. Reliable 2D motion drives tangential offset up to ±0.08W with 0.60 s relaxation. Maximum bend 0.22, added area cap 0.10, attack 0.08 s, release 0.90 s. |
| F4 | Fixed 50% core, total 50–90%. Transition 0.25–0.45 s, high dwell 0.4–0.8 s, low dwell 0.1–0.2 s. |
| F5 | Contact-gated radius 0.48, displacement 0.20 to 0.27, release 0.60 s, radial taper `(1-r²)^1.5`. |
| F6 | Mix 0.97, recovery branches 10 and 20 s, buildup 0.075 s. Slower initial buildup can reduce early traces. |
| F7 | High-load saturation toward a fixed RGB plateau. The transition depends on contact and the optical residual. |
| T1 | Shared delay of 96–168 frames. Seeded accumulation 72–108, dwell 24–36 and drain 36–60 frames. |
| T2 | Nominal hold of 72 frames. Short holds 72–86, long holds 130–144, fresh recovery 4–12 frames. Stop at the planned end. |
| T3 | Same envelope as T1 on the right only. The left stream remains current. |
| C1 | Exchange the left and right fingertip streams throughout the active window. |
| C2 | Base shift [96, 0] px, vertical slip 32–44 px, rotation 4–8°, transition 0.15–0.30 s, dwell 0.35–0.80 s. Fill edges from rest without wrapping. |
| A1 | Both tactile samples are absent throughout the active window. Preserve missing-source flags. |
| A2 | Exactly 85% planned loss. Ordinary bursts 8–14, long bursts 24–36, fresh recovery 2–3 frames. |

**F6 timing.** All four frozen records use **10 and 20 s**. The report
appendix lists 1.2 and 2.4 s. The discrepancy remains unresolved.
Use the frozen values to interpret these runs.

T1 and T3 hold the first frame during warmup. Source indices never reverse,
advance more than three frames per tick or read ahead. During a dwell,
source frames advance at a constant delay. Distinguish the planned delay
from the age of the frame actually sampled by the policy.

A2 erases 238, 255, 425 or 510 frames in planned windows of 280, 300, 500
or 600 frames respectively. Early termination exposes only the scheduled
prefix. Policy sampling can further change the observed loss rate. Record
the missing source with index `-1` even if an adapter later fills in zeros.

## Optical response

Here `X` denotes the current raw RGB image and `B` the calibrated raw rest
image for the same fingertip. The operators approximate sensor behavior.
The parameters have no measured force or material calibration.

### F2 · Spatial sensitivity attenuation

The core returns `B` byte for byte, including its stationary texture and
markers. Its gain is zero. The periphery attenuates the entire `X − B`
residual using the spatial weights and dynamic boundary. The 0.005 gain
applies only to this periphery. Pixels outside the support stay unchanged.

### F3 · Persistent surface artifact

For normalized RGB, a scar mask `M` and color offset `d`, the output is
`Y = quantize(clip(X + M * d, 0, 1))`. This operation includes marker cores
and guard regions. Pixels with zero mask weight are copied exactly.
Marker-free shading drives the mask dynamics only.

The motion gates check similarity, improvement and magnitude over
0.10–0.80 s. Release begins when motion loses support. The calibrated
center and slope stay fixed. Contact position and clipping can limit the
lobe. Keep the calibrated geometry even when less of the scar is visible.

### F5 · Contact shape distortion

The maximum radial derivative is 1.5. At radius 0.48 and maximum displacement
0.27 the Jacobian lower bound is `1 - 1.5 * 0.27 / 0.48 = 0.15625`.
Validation reconstructs the bound independently.

### F6 · Residual imprint

Let `R = X − B`. Each branch chooses its loading or recovery time constant
by comparing the magnitude of `R` with the magnitude of its previous history.
For each branch `j`, slow-history share `s` and mix `m`, compute

```text
a_j = exp(-dt / tau_j)
H_j = a_j * H_j_previous + (1 - a_j) * R
H   = (1 - s) * H_fast + s * H_slow
Y   = quantize(clip(B + (1 - m) * R + m * H, 0, 1))
```

The raw residual includes old and current marker locations. Each finger
starts at rest with zero history. Pre-window frames warm the state while
the delivered images remain clean. The first sample uses one sensor
period. Duplicate timestamps add no memory. A new session clears history.

### F7 · High-load saturation

For RGB in [0, 1], the fixed spatial plateau is `P = B + 0.15 * (1 - B)`. It is independent of the current color, direction and marker displacement. Let q be the norm of the marker-free optical residual. The knee and transition width are both 0.002.

- At q ≤ 0.002, preserve X.
- For 0.002 < q < 0.004, blend full RGB toward P with smoothstep.
- At q ≥ 0.004, return quantized P exactly, including marker locations.

Only contact frames in the enabled window qualify. The saturated region may move even though the plateau is fixed. Unreliable estimates cannot establish load. The zero-indentation calibration supplies B. The headroom, thresholds and transition are engineering assumptions without measured high-load calibration.

## Replay a recording offline

The [preview tools](../../examples/preview/README.md) default to synthetic
contact. To inspect a native recording, provide its matching receipt,
calibration and per-side rest references. Replace the paths below with
your files and use a fresh output directory.

```sh
python examples/preview/render_dynamic_noise.py \
  --recorded-source /path/to/lift_bottle_raw90.npz \
  --source-receipt /path/to/lift_bottle_receipt.json \
  --calibration-evidence /path/to/historical-preview/manifest.json \
  --active-frames 280 --source-hz 60 --display-stride 1 \
  --ffmpeg /path/to/ffmpeg --output /path/to/new-empty-output
```

The renderer checks the recording and array hashes and keeps the original
timestamps, depth phases, camera views and joint observations. Depth code 3
means local unloading. A missing frame, a short recording or a clock mismatch
cannot be fixed by interpolation or looping.

Use the same recording, sensor rate and seed to compare operators. Raw
RGB, resized policy inputs, encoder outputs and closed-loop task outcomes
answer different questions. For N0 with `tactile_denoise=true`, distinguish
observed global encodings from generated policy conditioning. See
[N0 input normalization](../archive/n0-inputs.md) and the
[historical templates](../../examples/protocols/README.md#historical-templates).
