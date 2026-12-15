# Mechanism-driven faults v1

This historical profile explains frozen artifacts. See [v3 variants](dynamic-noise-v3.md) and the [formal baseline](noise-baseline.md) for later configurations. The retired `bounded_correlated_v1` candidate has no fallback.

## Contract

`materialize_noise_contract()` compiles `robotactile_shared_noise_contract_v3` with `mechanism_driven_v1` for the nine rows below. The [template](../examples/protocols/mechanism_driven_v1.json) starts at index 5 and requires task, cohort and reference binding. Explicit `start_index=[0,1]` selects onset once per task and seed. Static schema v2 stays unchanged.

The hash covers version, seed, clock, drivers, bounds, initial and reset state, missing-driver policy and evidence level. Reject unknown fields, retired profiles, registry mismatches and edited compiled parameters. A new mechanism requires separate lineage because effective exposure may change.

| Code | v1 mechanism |
|---|---|
| F1 | Shared slow RGB drift over an 8 s correlation time with bounded channel differences. Relative gain change ≤5%, offset ≤0.005. Preserve onset and ramp. |
| F2 | Fixed anchor. A filtered clean/rest contact proxy modulates depth, extent and shape while preserving partial response, markers and support. |
| F3 | Anchored band bends and changes width with local response and reliable translation. Preserve total pixel area and hold state during FREE and release. Measure actual contact overlap separately. |
| F5 | Current-frame contact controls direction, shape and amplitude around a fixed center. Use 80–100% of base peak, minimum side 48, interior support and unchanged exterior. Reject folds and clipping. |
| F6 | Causal loading, history EMA and unloading with fixed mix, buildup and recovery coefficients. |
| A2 | Burst and recovery schedule with exact planned loss and an explicit feasible burst cap. |
| T1 | Shared queue accumulates, dwells and drains. Lag ranges from zero to base lag with changes of at most one per frame. No future or reversed reads. |
| T2 | Each hold binds its own source and obeys the compiled duration cap. Require at least one recovery frame and preserve source timestamps. |
| T3 | Relative skew on one fixed side returns to synchronization. The reference side stays current. |

A1 absence, F4 local or full blackout, F7 saturation, C1 sensor swap and C2 misregistration retain static definitions. Pre-injection RGB, rest, source time and contact phase are engineering proxies. Insufficient evidence must not generate motion. No measured force, shear, slip or hardware calibration is implied.

## Timing and evidence

Reset optical state per episode. Repeated source timestamps do not advance it. Transport events use dense delivery indices. Bind `schedule_horizon` to the planned stop. Validate only the executed prefix after early termination. Check the full source map during compilation and session initialization and size the cache by maximum actual age.

`StreamingFaultSession.last_diagnostics` exposes a read-only snapshot. The `dynamic_evidence` sidecar binds per-frame source state and optical parameters to the manifest, clean and delivered traces and row hashes. Keep it out of observations. `noise_validation` checks provenance and independently reconstructs state and pixels. Hashes establish consistency without authenticating origin or physical realism.

## Offline preview

```bash
PYTHONPATH=src .venv/bin/python -m robotactile.observation_preview \
  condition-result.json new-preview-directory --indices 0 1 5 10 20 40
```

Open the exported `index.html` locally for sampled clean and delivered images, differences, provenance and parameters. `--n0-live-profile` gives deterministic reconstruction. Missing server tensors remain unavailable. A tensor witness requires a real forward pass with explicit tactile encoder and argument binding. Shared VAE call order or shape cannot identify the branch. Limit query prefix, calls and bytes to bound synchronization and capture costs.

## Historical check commands

```bash
PYTHONPATH=src .venv/bin/python -m pytest -q tests
.venv/bin/ruff check src/robotactile tests
```

See [historical validation](dynamic-noise-validation.md) for the CPU and preview evidence and its limits.
