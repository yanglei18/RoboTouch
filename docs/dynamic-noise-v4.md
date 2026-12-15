# Visible dynamics v4

[Local v4](../examples/protocols/mechanism_driven_v4.json) uses schema v6 with clean frame 0 and onset at index 1. F3, F5, C2, T1, T3 and A2 select `mechanism_driven_v4`. F4 has a separate area profile. This historical description establishes no deployment or reproduction.

## Dense source time

`dense_observation_period_s = physics_steps_per_action / sim_hz`. The numerator already counts physics ticks. Native N0 uses 2/120 s (60 Hz), retrained N0 12/120 s (10 Hz), and native ACT 1/120 s. Query size, wall time and RPC latency do not set cadence. The N0 training backend corrected `convert_raw_observation` timestamps from 120 Hz to dense source time.

The v6 template declares 60 Hz. Preparation derives cadence from the backend configuration. The loader rejects mismatched declared periods before model or simulator startup, including historical declarations. `StreamingFaultSession` checks clean input cadence for every family with `clock_basis=dense_observation_source_time`. Temporal maps use integer indices and continuous effects use source seconds. Keep original archives for historical replay. A corrected backend requires a new manifest and source hash when the old declaration conflicts.

## Parameters at 60 Hz

| Code | Behavior |
|---|---|
| F3 | Permanent calibrated core. Reliable motion drives an attached lobe up to 0.22 of the short side, width 0.50W and at most 0.10 added image area. Attack 0.08 s, release 0.90 s. Reversal passes through zero. The 0.85 target measures task contact coverage. Clipping and contact position limit actual area. |
| F4 | Fixed 50% core with up to 40% extra loss. Seeded per-slot smoothstep over 0.30–0.55 s, endpoint dwell 0.15–0.25 s. |
| F5 | Contact and motion gates, no folding. Base displacement 0.20 of the short side, mature gain 0.35, cap 0.27, support 0.48. Attack and direction 0.12 s, release 0.40 s. |
| C2 | Shift [96, 0] px, vertical slip 24–36 px, rotation 3–6°, transition 0.15–0.30 s, dwell 0.35–0.80 s. Fill from rest without wrapping. |
| A2 | Planned loss 85%. Ordinary bursts 8–14 frames, long bursts 18–24 frames about 10% of the time by burst count. Fresh recovery 2–3 frames. Keep absence distinct from adapter zero-fill. |
| T1, T3 | Delay 96–168 frames (1.6–2.8 s), rise/hold/drain 96/24/48 frames. T1 shares a queue across fingers. T3 delays only the right. Use `max(0,index-delay)` without reversal or future reads. |
| F1, F2, F6, T2 | Retain v3 mechanisms. F1 ramps over six frames (0.10 s). T2 nominal hold is 48 frames (0.80 s). |
| F7, C1, A1 | Retain saturation, sensor swap and absence. |

A2 removes 255/425/510 frames over 300/500/600 active frames. Reject infeasible integer quotas or recovery intervals and retain the planned prefix on early termination. T1/T3 reduce the previous 360-frame base delay, shortening startup holds. Report source progression and age separately from task success. The parameters lack physical sensor calibration.

## Offline preview

```sh
python examples/preview/render_dynamic_noise.py --help
python -m pytest -q tests/test_visible_contract_v6.py tests/test_visible_event_schedules.py tests/test_visible_spatial_dynamics.py tests/test_dense_source_clock.py
```

The renderer defaults to synthetic contact. Compare versions on identical clean input and cadence, retaining hashes, manifests, source maps, area traces and decode checks. Recorded mode checks NPZ, array and receipt hashes and preserves bound calibration, per-side rest, RGB, depth phase, source time, vision and proprioception. Depth code 3 denotes local unloading. Missing frames, short recordings and cadence mismatches fail without interpolation or looping.

```sh
python examples/preview/render_dynamic_noise.py \
  --recorded-source /path/to/lift_bottle_raw90.npz \
  --source-receipt /path/to/lift_bottle_receipt.json \
  --calibration-evidence /path/to/historical-preview/manifest.json \
  --active-frames 280 --source-hz 60 --display-stride 1 \
  --ffmpeg /path/to/ffmpeg --output /path/to/new-empty-output
```

The historical example used 281 of 293 frames from `lift_bottle/clean/90.hdf5` at 60 Hz, including 238 A2 erasures over 280 active frames. UniVTac/Taxim supplied native simulation data and a calibrated zero-indentation counterfactual. F3 masks came from kernel diagnostics on that recording. The clip provides no physical sensor measurements, encoder captures, closed-loop outcomes or evidence for events outside its duration.
