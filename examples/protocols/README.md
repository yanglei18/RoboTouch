# RoboTouch fault protocols

Use the [default RoboTouch contract](mechanism_driven_v5_response_v2.json) for formal evaluations. Pair Clean and all 14 faults at severity S5 using the [shared evaluation rules](../../docs/noise-baseline.md). Each task uses the same 100 test seeds (`2026101021` through `2026101120`) across conditions.

Frame 0 is clean. All fault windows open at frame 1, subject to contact gates. F1 ramps over six frames at 60 Hz or twelve at 120 Hz. Clean remains unchanged throughout. Changing onset affects exposure, schedules and hashes.

F3 applies a raw RGB scar. F6 uses the full raw residual from rest. Neither restores current markers. All four frozen records use F6 recovery times of **10 and 20 s**. Preserve these values when interpreting the runs, even though the report appendix lists 1.2 and 2.4 s.

Bind the task, cohort and references explicitly. Use `materialize_noise_contract()` to compile the contract. New model preparers must call `require_baseline_protocol()` before queue creation or deployment, as in the [N0 batch preparer](../deployment/prepare_noise_batch.py). Keep input and execution records separate.

See the [repository guide](../../README.md), [fault schedules and optical equations](../../docs/faults/mechanisms.md). [N0 uint8/255 normalization](../../docs/archive/n0-inputs.md) is tracked separately and leaves historical batches unchanged.

## Historical templates

Use these templates to interpret older manifests. For a new evaluation, use the default contract above.

| Template | Scope |
|---|---|
| [Raw-rest core and fixed plateau](mechanism_driven_v5_response_v1.json) | Local F2 raw-rest core and F7 fixed plateau. The other twelve conditions match the variable-cycle template. |
| [Variable cycles](mechanism_driven_v5.json) | Wider F3 lobe and F5 taper, stronger C2 slip, variable T1/T3 cycles. F4 spans 50–90% and A2 drops 85%. |
| [Attached F3 boundary](mechanism_driven_v4.json) | N0 at 60 Hz, attached F3 boundary, 50–90% F4, 85% A2 and T1/T3 delays of 96–168 frames. |
| [Dynamic F4 from frame 1](mechanism_driven_v3_f3_pronounced_f4_dynamic50_80_a2_60_index1.json) | Historical index-1 batch source. Pronounced F3, dynamic F4 at 50–80%, A2 at 60%. |
| [Dynamic F4 from frame 5](mechanism_driven_v3_f3_pronounced_f4_dynamic50_80_a2_60.json) | Index-5 source for earlier dynamic F4 videos and offline evidence. |
| [Fixed F4](mechanism_driven_v3_f3_pronounced_f4_70_a2_60.json) | Intermediate variant with fixed 70% F4 and 60% A2. |
| [Pronounced F3](mechanism_driven_v3_f3_pronounced.json) | Pronounced F3 only, without dynamic F4. |
| [Static F4](mechanism_driven_v3.json) | 7.5% F3 envelope and static F4. |
| [Second compatibility template](mechanism_driven_v2.json) | Historical compatibility. |
| [First compatibility template](mechanism_driven_v1.json) | Historical compatibility. |
| [Availability from frame 5](s5_index5_availability_v1.json) | Historical availability profile starting at index 5. |
| [Availability from frame 0](s5_index0_availability_v1.json) | Legacy availability profile starting at index 0. |
