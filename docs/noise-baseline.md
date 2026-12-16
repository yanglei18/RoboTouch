# Default RoboTouch perturbation protocol

RoboTouch pairs Clean with 14 faults at severity S5. Frame zero stays clean.
Each fault window opens at frame one. The SDK, gallery and N0 batch preparer
select these definitions automatically. The [technical report guide](benchmark.md)
explains how the benchmark compares policies. See [fault mechanisms](faults/mechanisms.md)
for the schedules and RGB equations.

## Reference sources

- [Default contract](../examples/protocols/mechanism_driven_v5_response_v2.json)
  SHA256 `e2b0346fff4a8f1b5b49d164438ed18e9e3308df39356ed209dac0d57a11ec2c`.
- **60 Hz** task protocols from the [N0-TWAM campaign](archive/checkpoints.md#n0-twam).
- **120 Hz** task protocols from the [ACT campaign](archive/checkpoints.md#act).
  FTP-1 inherits this approved derivation directly. Do not convert it twice.
- **Reference video** listed under `video_reference.artifact` in the
  [baseline record](../src/robotouch/noise_baseline.json). The supplied
  copy matched all 281 decoded frames despite different MP4 container bytes.
  It shows an offline replay of a 60 Hz `lift_bottle` simulation with operator
  seed 17. It contains neither model encoder captures nor physical sensor footage.

[noise_baseline.json](../src/robotouch/noise_baseline.json) records catalog
and protocol source hashes for both batches, per-task content hashes for all
materialized manifests, rest and condition-order hashes, cohort and evidence
requirements. It excludes model weights, addresses and credentials. These
values come from frozen artifacts. They provide no new experimental or
acceptance results. Never regenerate hashes to admit a deviation.

## Rules for all models

1. Use 15 conditions comprising Clean, F1–F7, T1–T3, C1–C2 and A1–A2.
   All 14 faults use S5 and start their windows at observation 1.
2. Pair seeds `2026101021..2026101120` within each task for 100 test rollouts
   per condition. Inherit operator seeds, condition order, both slot definitions,
   task-specific calibration and rest references, and the full planned window
   from the frozen manifest at the corresponding sampling rate.
3. Preserve all manifest parameters, including dynamic events, spatial settings,
   time constants, missing-data rules and early-termination prefixes. Examples
   include F1 gain `[0.04,0.12,0.30]`, F2 zero core gain and peripheral gain
   `0.005`, F3 coverage `0.85`, F4 maximum dynamic area `0.90`, F6 mix `0.97` and A2 erasure `0.85`.
   Validation uses the complete manifest hash.
4. Preserve acceptance rules, input evidence, noise validation and reset pairing.
   Bind model identity, checkpoint and native action implementation to each
   model's own approved protocol. Keep N0 model and backend configuration
   hashes specific to N0.
5. Models may support a subset of the eight approved tasks. Disclose unsupported
   tasks, missing optical response prerequisites and invalid or missing input
   evidence. Never substitute Clean, increase noise, change physical parameters,
   select favorable seeds or add retries to force alignment.

## Sampling at 60 Hz and 120 Hz

Use only the [approved 60 Hz to 120 Hz conversion](../src/robotouch/kernel/sampling.py).
Preserve physical durations across grids.

| Parameter | 60 Hz frames | 120 Hz frames | Duration |
|---|---:|---:|---:|
| F1 ramp | 6 | 12 | 0.1 s |
| T1/T3 baseline | 96 | 192 | 1.6 s |
| T2 | 72 | 144 | 1.2 s |

Keep continuous time constants fixed and convert the discrete F6 decay
coefficient accordingly. Generate events with the original seed and 60 Hz
timing before mapping them to 120 Hz. Resampling or changing only
`sample_period_s` breaks the contract.

Observation 0 receives no perturbation. If the first frame is
at time zero, injection starts at 16.67 ms at 60 Hz and 8.33 ms at 120 Hz.
The frozen batches differ by one 120 Hz tick. The video covers about 4.67 s.
Use each task's frozen window, such as 8.33 s for `lift_bottle`.

For other rates, new tasks or models requiring different references, report
the missing profile and obtain specific authorization. Preserve prior N0, ACT
and FTP-1 runs even when their frames differ from the video.

## Preparing new batches

The N0 batch preparer uses the packaged default when you omit `--contract`.
An explicit JSON file must contain the same definitions. To inspect a fresh
copy in Python, use `robotouch.load_default_contract()`.

`prepare_noise_batch.py` checks the canonical contract, template noise and
cohort before creating the output directory. After materialization it checks
the complete protocol and records `manifest.json.noise_baseline`. This preparer
targets N0 at 60 Hz. ACT, FTP-1 and subsequent model preparers must reuse the
approved frozen manifests and run this check before writing a queue or deploying.

```python
from robotouch.noise_baseline import require_baseline_protocol

# Validate the complete single-task protocol bound to the model without changing it.
baseline_receipt = require_baseline_protocol(document)
# Save the receipt in the new batch manifest before continuing queue preparation.
```

The function accepts only approved 60/120 Hz task parameters and cohorts.
It compares every full condition manifest, rest reference, order and evidence
rule. Mismatches raise field-specific errors. There is no bypass, automatic
repair or retry increase. Every new custom preparer must call this function.

Historical compilation and reading APIs, `FrozenProtocol.load/from_dict`,
existing queue recovery, controllers, publishers and workers retain their
original behavior to preserve execution and acceptance identities. Passing
preparation grants no deployment or launch authority. The original baseline
change added local rules and preparation checks only. It involved no deployment,
launch, rerun, additional testing or audit.

## Interpreting results

The baseline matches perturbation mechanisms, doses, timing rules and paired
seeds. Model trajectories can change contact area, contact timing and actual
exposure. Per-frame RGB, contact trigger rates and task success rates may differ.

Use policy-boundary evidence, source and delivery timestamps, and noise
validation records from formal artifacts to describe actual inputs and exposure.
Report untriggered faults, missing inputs and task failures separately. The
offline video cannot establish model-specific inputs. Preserve parameters
regardless of the observed performance drop.
