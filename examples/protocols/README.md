# RobTouch fault contracts

The [formal baseline](../../docs/noise-baseline.md) selected on 2026-11-06 is **v5-response-v2 / S5 / index-1**, aligned with frozen N0 (60 Hz) and ACT (120 Hz) inputs. Bind the task, cohort and references explicitly. Pass `--contract` to preparation tools and compile with `materialize_noise_contract()`. New model preparers must call `require_baseline_protocol()` before queue creation or deployment, as in `prepare_noise_batch.py`. No mutable `current.json` alias or automatic manifest migration is supported.

The report appendix lists F6 recovery times of 1.2 and 2.4 s. All four frozen v5-response-v2 records specify 10 and 20 s. Preserve the frozen values when interpreting those runs.

| Template | Scope |
|---|---|
| [mechanism_driven_v5_response_v2.json](mechanism_driven_v5_response_v2.json) | Formal baseline. F3 uses a raw RGB scar and F6 uses the full raw residual from rest. Neither restores current markers. |
| [mechanism_driven_v5_response_v1.json](mechanism_driven_v5_response_v1.json) | Local F2 raw-rest core and F7 fixed plateau. The other twelve conditions match v5. |
| [mechanism_driven_v5.json](mechanism_driven_v5.json) | Schema v7. Wider F3 lobe and F5 taper, stronger C2 slip, variable T1/T3 cycles. F4 spans 50–90% and A2 drops 85%. |
| [mechanism_driven_v4.json](mechanism_driven_v4.json) | Schema v6. N0 at 60 Hz, attached F3 boundary, 50–90% F4, 85% A2 and T1/T3 delays of 96–168 frames. |
| [mechanism_driven_v3_f3_pronounced_f4_dynamic50_80_a2_60_index1.json](mechanism_driven_v3_f3_pronounced_f4_dynamic50_80_a2_60_index1.json) | Historical index-1 batch source. Pronounced F3, dynamic F4 at 50–80%, A2 at 60%. |
| [mechanism_driven_v3_f3_pronounced_f4_dynamic50_80_a2_60.json](mechanism_driven_v3_f3_pronounced_f4_dynamic50_80_a2_60.json) | Index-5 source for earlier dynamic F4 videos and offline evidence. |
| [mechanism_driven_v3_f3_pronounced_f4_70_a2_60.json](mechanism_driven_v3_f3_pronounced_f4_70_a2_60.json) | Intermediate variant with fixed 70% F4 and 60% A2. |
| [mechanism_driven_v3_f3_pronounced.json](mechanism_driven_v3_f3_pronounced.json) | Pronounced F3 only, without dynamic F4. |
| [mechanism_driven_v3.json](mechanism_driven_v3.json) | Base v3 with a 7.5% F3 envelope and static F4. |
| [mechanism_driven_v2.json](mechanism_driven_v2.json) | Historical v2 compatibility. |
| [mechanism_driven_v1.json](mechanism_driven_v1.json) | Historical v1 compatibility. |
| [s5_index5_availability_v1.json](s5_index5_availability_v1.json) | Historical availability profile starting at index 5. |
| [s5_index0_availability_v1.json](s5_index0_availability_v1.json) | Legacy availability profile starting at index 0. |

Historical templates document compatibility. Their presence neither authorizes runs nor establishes reproduction. In index-1 profiles frame 0 is clean. All 14 windows open at index 1, with contact gates and a six-frame F1 ramp in the historical 60 Hz setup. Clean stays unchanged. Changing onset alters exposure, schedules and hashes. Keep separate input and execution lineages.

See the [repository guide](../../README.md), [v3 variants](../../docs/dynamic-noise-v3.md), [v4 source clock](../../docs/dynamic-noise-v4.md), [v5 schedules](../../docs/dynamic-noise-v5.md), [response-v1](../../docs/optical-response-v1.md) and [response-v2](../../docs/optical-response-v2.md). The optical registry revisions retain schema v7. [N0 uint8/255 normalization](../../docs/n0-input-normalization.md) has its own revision and does not change historical batches.
