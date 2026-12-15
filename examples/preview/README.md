# Offline tactile noise preview

From the repository root, with the package, NumPy, Pillow and FFmpeg
(or `imageio-ffmpeg`) available, choose a new or empty output directory.

```bash
python examples/preview/render_dynamic_noise.py --output /tmp/robtouch-preview
```

The default loads [v5-response-v2](../protocols/mechanism_driven_v5_response_v2.json)
and checks its contents against the packaged baseline. It renders Clean and
14 S5 faults at 60 Hz. Frame 0 precedes onset at `start_index=1`. The default
processes 601 frames and displays every third frame at 20 fps. Display stride
does not change the kernel clock.

Open `index.html` for the gallery and `provenance.json` for the source,
template, comparison versions and seed. The default uses synthetic RGB,
preview rest and spatial calibration, and a single operator seed of 17.
Only the template is frozen here. The gallery provides no policy-input witness,
closed-loop rollout, real-robot measurement or success rate.

## Historical comparisons

Use `--contract examples/protocols/mechanism_driven_v4.json` to replay the
historical v4 preview. Use `--comparison-contract examples/protocols/mechanism_driven_v4.json`
to compare v4 with the default. Without a comparison file, the script constructs
historical v3 comparisons for F3, T1 and T3 only. The F3 mask video uses a
separate synthetic motion fixture unless recorded replay is selected.

## Optional sources

- `--source-npz` supplies arrays with the shapes documented in the script.
  The preview still uses synthetic calibration.
- `--recorded-source` requires a matching `--source-receipt` and
  `--calibration-evidence`. This replays a prefix of recorded simulator RGB
  with a counterfactual rest reference. Diagnostic masks do not establish
  model exposure. A black panel represents an absent payload.

The source cadence must match the selected contract. Changing `--source-hz`
alone cannot produce a 120 Hz baseline.
