# Challenge dynamics v5

[Base v5](../examples/protocols/mechanism_driven_v5.json) uses schema v7, `mechanism_driven_v5`, `materialize_noise_contract()` and the existing delivery and validation paths. Earlier manifests retain their own profiles. The table describes the local N0 variant at 60 Hz, with clean frame 0 and onset at index 1. These are engineering assumptions. See the [earlier optical response](optical-response-v1.md), [raw RGB equations](optical-response-v2.md) and [default protocol](noise-baseline.md) for later revisions.

**F6 discrepancy.** The report appendix lists 1.2 and 2.4 s. All four frozen records for the default protocol use 10 and 20 s. Use the frozen values for those runs. The difference remains unresolved.

| Code | Base v5 behavior |
|---|---|
| F1 | RGB gain and offset, nonzero response and six-frame ramp. Low dwell 2–4 s, high dwell 0.5–1 s. |
| F2 | Fixed core and support, retained gain 0.005, peripheral expansion parameter 0.50, loading 0.20 s, recovery 1.25 s. Measure added area separately. |
| F3 | Fixed calibrated core with attached lobe of tangential width 0.65W. Reliable 2D motion drives tangential offset up to ±0.08W with 0.60 s relaxation. Maximum bend 0.22, added area cap 0.10, attack 0.08 s, release 0.90 s. |
| F4 | Fixed 50% core, total 50–90%. Transition 0.25–0.45 s, high dwell 0.4–0.8 s, low dwell 0.1–0.2 s. |
| F5 | Contact-gated radius 0.48, displacement 0.20 to 0.27, release 0.60 s, radial taper `(1-r²)^1.5`. |
| F6 | Mix 0.97, recovery branches 10 and 20 s, buildup 0.075 s. Slower initial buildup can reduce early traces. |
| F7, C1, A1 | Retain v4 saturation, fixed sensor swap and continuous absence. Record missing sources separately from adapter zero-fill. |
| T1 | Shared delay of 96–168 frames. Seeded accumulation 72–108, dwell 24–36 and drain 36–60 frames. |
| T2 | Nominal 72 frames. Short holds 72–86, long holds 130–144, fresh recovery 4–12 frames. Censor at the planned end. |
| T3 | Same envelope as T1 on the right only. The left stream remains current. |
| C2 | Base shift [96, 0] px, vertical slip 32–44 px, rotation 4–8°, transition 0.15–0.30 s, dwell 0.35–0.80 s. Fill edges from rest without wrapping. |
| A2 | Exactly 85% planned loss. Ordinary bursts 8–14, long bursts 24–36, fresh recovery 2–3 frames. |

## Interpretation

F3 retains similarity, improvement and magnitude gates over 0.10–0.80 s. Release starts when current motion loses support. The calibrated center and slope stay fixed. Contact position and clipping can limit the lobe. Never enlarge it online to meet a visual target.

F5 keeps radius 0.48 because 0.55 exceeds the support constraint. The maximum radial derivative of 1.5 gives a Jacobian lower bound of `1 - 1.5 * .27 / .48 = .15625`. Validation reconstructs this bound independently.

T1 and T3 hold the first frame during warmup. Source indices never reverse, read ahead or advance more than three frames per step. Dwell holds the delay constant while source frames advance. Report planned delay and observed source age separately. A2 erases 238/255/425/510 frames over planned windows of 280/300/500/600. Reject infeasible quotas. Early termination takes the frozen prefix. Model sampling at 20 Hz can change the observed loss rate. Changes in exposure preclude an equal-dose comparison.

## Offline entry points

```sh
PYTHONPATH=src python -m pytest -q tests/test_challenge_contract_v7.py tests/test_challenge_optical_v5.py tests/test_challenge_schedules_v5.py
python examples/preview/render_dynamic_noise.py --help
python examples/preview/analyze_sampled_noise.py --help
```

Compare `--contract examples/protocols/mechanism_driven_v5.json` against `--comparison-contract examples/protocols/mechanism_driven_v4.json` using the same seed, native [recording, receipt and calibration](dynamic-noise-v4.md), rest and clock. Preserve recording length. Raw kernel RGB, sampled and resized BF16 adapter input, pretrained VAE responses and closed-loop success are distinct evidence. For `--codes` including A1/A2, supply `--zero-fill-native-shape H W 3` only at the model boundary. Keep missing source flags and index −1.
