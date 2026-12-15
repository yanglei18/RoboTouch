# Mechanism-driven faults v3

`materialize_noise_contract()` compiles `robotactile_shared_noise_contract_v5` with `mechanism_driven_v3`. Select the [base v3 template](../examples/protocols/mechanism_driven_v3.json) or a [specific variant](../examples/protocols/README.md) via `--contract`. These are historical profiles. See the [formal baseline](noise-baseline.md) for current requirements.

## F3 motion evidence

Bilinear backward sampling resolves subpixel motion without wrapping. Compare stationary and translated explanations on the same valid pixels of channel-normalized clean RGB. Require reliable contact, sufficient optical support, similarity ≥ 0.98, improvement ≥ 0.0001 and displacement in (0.0005, 0.08].

Prefer adjacent frames. If necessary, look back 0.10–0.25 s within a 32-frame buffer. Current local motion must support the same direction and improve the match. Never bridge gaps beyond 0.25 s. Clear history on contact loss or missing drivers. Repeated source times leave state unchanged and backward time fails.

Base v3 normalizes the target direction and retains the permanent core. The attached boundary bends up to 7.5% of the short side with 0.20 s attack and 0.40 s release. Record mask area, added area, contact overlap, motion confidence and time baseline. Near-zero bend may leave discrete boundary pixels. Quantized uint8 input with an illumination offset at motion stop can retain evidence for one extra frame in a narrow off-center contact. Optical matching cannot establish physical shear.

## Historical variants

- `mechanism_driven_v3_f3_pronounced.json` selects `f3_intensity_variant="pronounced_boundary_v1"` only for `F3_persistent_surface_artifact` under v3. The combined L1 displacement cap becomes 18% of the short side in state and rendering. Attack is 0.12 s and release 0.60 s. Core, color, calibration, gates and the other thirteen manifests stay unchanged. Measure visible area and pixel effects separately.
- `mechanism_driven_v3_f3_pronounced_f4_70_a2_60.json` uses fixed 70% F4 and 60% A2.
- `mechanism_driven_v3_f3_pronounced_f4_dynamic50_80_a2_60.json` keeps index 5 and pronounced F3. F4 uses `mechanism_driven_f4_area_50_80_v1` and `intermittent_boundary_50_80_v1`. A fixed 50% core gains up to 30% extra area via seeded cubic smoothstep over 1.0–1.6 s with 0.15–0.35 s endpoint dwell. The 0.8 dose is a maximum. A2 targets 60% across the full plan. Early stops use its prefix.
- [Index-1 variant](../examples/protocols/mechanism_driven_v3_f3_pronounced_f4_dynamic50_80_a2_60_index1.json) changes only onset and `source_canonical_id` from the preceding template. All fourteen windows start at index 1 after clean frame 0. S5, contact gates and the six-frame F1 ramp remain. Legacy one-time [0,1] sampling is inactive. Derived schedules and manifest hashes change. Earlier videos cover index 5 only.

## Remaining base v3 behavior

| Code | Parameters relative to [v2](dynamic-noise-v2.md) |
|---|---|
| F1 | Alternate seeded low and high states in the outer 20% of the gain ranges. Common 0.6–1, channel 0.7–1, dwell 0.5–2 s, transition 0.1–0.4 s. Preserve ramp and offset. |
| F2 | Preserve support weights. Raise maximum load-driven extra area from 25% to 40%. |
| F5 | Peak `base*(1+0.15*load)`. Use updated motion evidence with contact, interior support and no-fold checks. |
| F6 | Retain 65% original recovery and 35% slow 20 s recovery, mix 0.97. |
| T1, T3 | Preserve v2 seeded queues with 0–2 s extra delay. T3 keeps one side current. |
| T2 | Alternate rounded 1–1.2× and 1.8–2× nominal holds. Seed selects the first type. Recover for 4–12 fresh frames and censor the tail. |
| C2 | Vertical slip 12–24 px and rotation 2–4°. Preserve translation, seeded signs, timing and rest fill. |
| A2 | Keep the planned count. Group recoveries into 2–3 frames, using the remaining feasible frames in short windows. |
| F4, F7, C1, A1 | Preserve static patch or full blackout, saturation curve, identity swap and null stream respectively. |

Exposure can change across profiles. Keep attempts separate. Compare the 293-frame 60 Hz recording on identical rest and calibration. Longer synthetic sequences cover algorithm behavior only. `prepare_n0_image` reconstructs adapter input. Use array hashes and diagnostics for evidence, excluding display overlays. Neither reconstructed images nor videos establish encoder capture or task success.

## Historical check commands

```bash
PYTHONPATH=src .venv/bin/python -m pytest -q tests
.venv/bin/ruff check src/robotactile tests
```
