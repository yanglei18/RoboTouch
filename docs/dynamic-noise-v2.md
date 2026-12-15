# Mechanism-driven faults v2

The [v2 template](../examples/protocols/mechanism_driven_v2.json) uses schema `robotactile_shared_noise_contract_v4` and `mechanism_driven_v2`. Schema v3 retains the nine [v1 mechanisms](dynamic-noise.md) and schema v2 retains static behavior. See [v3](dynamic-noise-v3.md) for subsequent variants and the [formal baseline](noise-baseline.md) for current use.

Bind task, cohort and reference through `materialize_noise_contract()`. The template uses S5, index 5 and a six-frame ramp. Explicit `start_index=[0,1]` samples once per task and seed. The manifest hash covers mechanism, seed, planned window, clock, initialization, reset, drivers, bounds and reference hashes. Preserve separate lineages even at the same base dose.

| Code | Historical behavior |
|---|---|
| F1 | Correlated common gain multiplier 0.6–1 and channel multiplier 0.7–1. Dwell 0.5–2 s, transition 0.1–0.4 s. Preserve offset and ramp. |
| F2 | Fixed weighted core with up to 25% extra area driven by load. Loading 0.25 s, unloading 1 s. |
| F3 | Permanent coating defect with attached boundary driven by reliable motion. Maximum bend 7.5% of the short side, response 0.4 s. Track extra area and contact overlap. |
| F4 | Static patch or full blackout. |
| F5 | Contact-gated distortion, 0.2 s direction response and mature amplitude 1–1.1× base. Require interior support, positive Jacobian and unchanged exterior. |
| F6 | Fast loading, 65% original recovery (10 s for S5) and 35% slow recovery (20 s), mix 0.97. Preserve history support and missing-history behavior. |
| F7 | Fixed knee and saturation curve. Input load determines affected area. |
| T1 | Shared base delay plus 0–2 s. Accumulate 2–4 s, dwell 0.5–1.5 s, drain 2–4 s back to baseline. Discard backlog without reversing or reading ahead. |
| T2 | Nominal 48 frames, actual hold 48–96 frames per source. Recover with 4–12 fresh frames. Censor the final hold. |
| T3 | T1 backlog on the designated delayed side only. |
| C1 | Fixed sensor swap. |
| C2 | Preserve translation. Add seeded vertical slip 8–20 px and rotation 1–3°, transition 0.15–0.5 s and dwell 1–3 s. Fill borders from rest without wrapping. |
| A1 | Continuous missing payload. Adapter zero-fill is separate. |
| A2 | Aperiodic bursts and recovery with exact planned loss. No query alignment or rescheduling after early termination. |

Optical and C2 state advances in source time. Reset per episode, ignore repeated timestamps and reject time reversal. Delivery events follow dense indices and use the frozen prefix. `StreamingFaultSession.last_diagnostics` records source age, startup and tail censoring, optical parameters and C2 pose and fill outside model observations. Bind clean, delivered and manifest hashes. Validate independently of injection.

RGB, rest and contact phase provide optical proxies only. C2 uses synthetic mechanical events. F3 and C2 may change exposure. The 360-frame baseline equals 6 s only at 60 Hz. The 4.867 s lift_bottle clip cannot cover 6–8 s delays or 20 s recovery. N0 `zero_fill_v1` belongs to model-side reconstruction. Longer synthetic examples and preprocessing previews cannot establish encoder capture, physical calibration or task success.

## Historical check commands

```bash
PYTHONPATH=src .venv/bin/python -m pytest -q tests
.venv/bin/ruff check src/robotactile tests
```
