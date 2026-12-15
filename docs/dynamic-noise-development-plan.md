# Historical v1 development plan

This plan records the original design split for [mechanism-driven v1](dynamic-noise.md). See the [repository guide](../README.md), [v3 variants](dynamic-noise-v3.md), [historical validation](dynamic-noise-validation.md) and [formal baseline](noise-baseline.md). Design targets do not establish current deployment or reproduction.

## Contract and state

Retain the public `materialize_noise_contract()` entry point. Preserve static schema v2 and bind the nine dynamic v1 operators under schema v3. Reject retired candidates, unsupported combinations and unknown fields. Freeze mechanism, seed, clocks, reference hashes, initialization, reset, driver policy, bounds and planned horizon. `static_parameter_view()` excludes only derived schedules. `rematerialization_inputs()` retains the profile and planned horizon. Never resample after early termination.

Use the [v1 parameter table](dynamic-noise.md) for the original bounds. The optical design covers F1 `response_drift_v1`, F2 `anchored_sensitivity_v1`, F3 `contact_contamination_v1`, F5 `contact_distortion_v1` and F6 causal memory. Derive per-slot state from clean observations, bound rest, contact phase and source time. Preserve static A1/F4/F7/C1/C2 behavior. The transport design covers A2 `burst_erasure_v1`, T1 `queue_delay_v1`, T2 `burst_freeze_v1` and T3 `clock_skew_v1`. Freeze complete maps on dense indices with causal reads and explicit recovery.

## Planned code responsibilities

Paths below are relative to `src/robotactile/` unless otherwise indicated. This table preserves the design breakdown. Consult the implementation for exact interfaces.

| Area | Modules and responsibilities |
|---|---|
| Contract | `noise_contract.py`, `kernel/operator_parameters.py`, `kernel/manifests.py` and `kernel/mechanism_profiles.py` handle dispatch, bounds, descriptor hashes and prefix semantics. |
| Optical | `kernel/optical/` contains the planned roles for `contact_dynamics.py`, `delivery.py`, `parameters.py`, `dynamics.py` and independent `validation.py`. |
| Transport | `kernel/streaming/event_schedules.py`, `kernel/streaming/session.py` and temporal logic compile and consume maps, enforce cadence and bound caches. |
| Validation | `operator_validators.py`, `kernel/closed_loop/validation.py` and `noise_validation.py` check profile semantics, exposure, censoring and provenance independently of injector claims. |
| Evidence | `engine.py` and `observation_archive.py` bind sidecars outside observations. `observation_preview.py`, `preview_html.py` and repository-level `examples/deployment/export_input_previews.py` present samples and evidence levels. |
| Encoder | `model_support/transport/n0_input_evidence.py` binds the tactile encoder explicitly while preserving transformer latent capture. |

## Acceptance criteria

Check manifest round trips, legacy hashes, deterministic resets, clock monotonicity, support, F3 area and motion evidence, F5 Jacobian bounds, F6 history, exact A2 counts, source causality, cache limits and censored tails. Reconstruct expected delivery independently and reject tampering. Keep clean frames, delivered payloads, adapter reconstructions and bounded forward captures distinct. Missing evidence stays unavailable.

Numerical bounds and references require explicit provenance. Do not tune them on task success or infer them from S5 alone. This historical plan grants no authority to launch jobs, change frozen batches such as `n0-twam-random01-all8-test10-20261010-v1`, or alter accepted results.
