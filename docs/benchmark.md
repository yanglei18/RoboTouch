# RoboTouch benchmark

## Paper summary

**RoboTouch: Benchmarking the Robustness of Visuo-Tactile Manipulation under Tactile Observation Failures**

[Authors and affiliations](../README.md) · [BibTeX](../README.md#citation) · December 2026 technical report

A camera can show that a gripper is still holding an object while a fingertip
sensor is replaying an earlier contact. Would a policy notice the delay?
RoboTouch studies how failures like this change the robot's next action
and, in turn, the contacts it makes later in the episode.

The benchmark pairs a clean episode with 14 fault conditions for the same
task and initial seed. Each fault modifies the tactile stream before policy
preprocessing. It can change whether an image arrives, what it shows,
when it arrives or which finger it describes. The physical task stays fixed.
The policy acts on the delivered observations, so trajectories can diverge.

The report studies ACT, FTP-1, N0-TWAM and N0-VTLA across eight manipulation
tasks, with [task coverage varying by policy](#policy-interfaces-in-the-report).
It asks when unreliable touch loses its advantage over vision alone, which
faults hurt each policy most and where average performance hides a large
drop on an individual task.

## From the report to the code

Try the [array API](data-format.md) to follow a single swap,
then [visualize all 14 faults](../examples/preview/README.md). When you
have a simulator, [connect a policy](development.md#run-one-closed-loop-episode)
to see how its actions change subsequent contacts.

| Report topic | Implementation | What to inspect |
| --- | --- | --- |
| Observation failures | [Operator IDs](../src/robotouch/kernel/constants.py) and [streaming session](../src/robotouch/kernel/streaming/session.py) | Which past or current sample reaches each finger |
| Fault definitions | [Default protocol](noise-baseline.md) and [sampling](../src/robotouch/kernel/sampling.py) | Dose, event timing, rest image and calibration |
| Closed-loop evaluation | [Episode engine](../src/robotouch/engine.py) and [UniVTAC backend](../src/robotouch/integrations/univtac_backend/) | Reset, policy calls, executed actions and terminal signals |
| Vision-tactile models | [Registry](../src/robotouch/models.py) and [policy adapters](../src/robotouch/model_support/policies/) | Camera views, normalization, checkpoint and action semantics |
| Input evidence | [Input validation](../src/robotouch/input_validation.py) and [noise validation](../src/robotouch/noise_validation.py) | What was delivered and which effects were observable |
| Robustness metrics | [Scoring counted outcomes](../src/robotouch/benchmark.py) and [exporter](../scripts/paper_reproduce.py) | Success rates, mRD, worst-fault and worst-task drops |

## Where the intervention happens

A Clean observation contains the two raw fingertip images, the camera
observations and robot state. For a fault condition, the kernel produces
$\widetilde{X}_t = F(X_{0:t})$ from the tactile stream before the adapter
resizes, normalizes or encodes it. It never reads future frames. The policy
receives its ordinary inputs without an extra fault label.

1. Reset to the task and seed for the condition. Start a fresh policy episode
   and fresh fault state. Use the task's own rest images and spatial calibration.
2. At each tactile tick, advance the session with the clean observation.
   In the reference protocol frame zero stays clean and injection starts at
   index one. The report uses 320 × 240 RGB images for each finger.
3. Pass the delivered sample through the policy's native preprocessing.
   Preserve missing-sample evidence even when the adapter presents a zero image.
   A delayed valid frame and a missing frame have different meanings.
4. Execute the policy's actions in the simulator. A change in touch can change
   the trajectory, which changes later camera views and contacts. The
   intervention itself leaves the camera stream, physics and task rules alone.
5. Record task outcome separately from input validation. A failed manipulation
   can supply valid evidence. An incomplete group cannot supply a matched
   Clean-versus-fault comparison.

For example, under T3, inspect the source timestamp of the right finger
against that of the left at the same delivery time. Two visually plausible
images can disagree in time. For F6, inspect the residual after release
against each finger's own rest image. One still frame cannot show either
mechanism reliably.

## Fault definitions

The table uses the report's names and the kernel's stable identifiers.
Archived condition labels append `-s5`, as in `F6-s5`. The descriptions
summarize the mechanism. The [frozen manifests](../examples/reproduction/frozen/)
supply exact task parameters for the archived runs.

| ID | Report name | What changes | Kernel identifier |
| --- | --- | --- | --- |
| A1 | Stream Absence | Withhold tactile samples throughout the active window. | `A1_stream_absence` |
| A2 | Frame Erasure | Erase 85% of the planned window in bursts separated by live frames. | `A2_frame_erasure` |
| F1 | Global Response Drift | Vary channel gain and offset over time across the image. | `F1_global_response_drift` |
| F2 | Spatial Sensitivity Attenuation | Suppress the response toward rest in a calibrated region. | `F2_spatial_sensitivity_loss` |
| F3 | Persistent Surface Artifact | Add a fixed color artifact whose boundary responds to contact. | `F3_persistent_surface_artifact` |
| F4 | Local Nonresponsive Patch | Alternate between 50% and 90% masked area on each finger. | `F4_local_nonresponsive_patch` |
| F5 | Contact Shape Distortion | Warp the contact pattern as contact develops. | `F5_contact_shape_distortion` |
| F6 | Residual Imprint | Mix the current rest-relative response with two decaying histories. | `F6_history_residual_imprint` |
| F7 | High-Load Saturation | Compress the response under contact. | `F7_high_load_saturation` |
| T1 | Fixed Latency | Delay both streams with a 1.6 s baseline and excursions up to 2.8 s. | `T1_fixed_source_delay` |
| T2 | Sample and Hold | Repeat a previous sample for short and long holds of 1.2–2.4 s. | `T2_held_last_freeze` |
| T3 | Cross-Sensor Skew | Apply the latency schedule only to the right stream. | `T3_inter_sensor_skew` |
| C1 | Sensor Identity Swap | Exchange left and right images at delivery. | `C1_sensor_identity_misrouting` |
| C2 | Frame Misregistration | Shift the frame horizontally and vary vertical slip and rotation. | `C2_frame_misregistration` |

The [availability and context handlers](../src/robotouch/kernel/streaming/availability_context.py),
[optical response](../src/robotouch/kernel/optical/delivery.py) and
[temporal buffer](../src/robotouch/kernel/streaming/temporal.py) share
one streaming session interface. See [F3 and F6 equations](optical-response-v2.md)
for the raw-image operations. These faults model observation failures.
Their parameter values do not calibrate physical damage to a real sensor.

## Policy interfaces in the report

All four models use both fingertips. The action count gives the number
executed per inference. The tactile clock drives the fault state.

| Model | Cameras | State and actions | Actions per inference | Action rate | Tactile rate | Report tasks |
| --- | --- | --- | ---: | ---: | ---: | ---: |
| ACT | Head | Joint positions | 1 | 120 Hz | 120 Hz | 8 |
| FTP-1 | Head, plus wrist on Insert Tube and Lift Can | Joint positions | 1 | 120 Hz | 120 Hz | 6 |
| N0-TWAM | Head and wrist | End-effector pose | 24 | 60 Hz | 60 Hz | 8 |
| N0-VTLA | Head and wrist | Joint positions | 50 | 10 Hz | 60 Hz | 7 |

The same 0.1 s ramp spans 6 samples at 60 Hz and 12 at 120 Hz. VTLA's
10 Hz action rate does not change its 60 Hz tactile clock. The common
index-one onset occurs at 16.67 ms or 8.33 ms respectively on the two
tactile grids. The [timing guide](noise-baseline.md) explains how to reuse
the frozen schedules. Matching the schedule cannot guarantee equal exposure
after different contacts or early episode termination.

## Report and archive

The report specifies 100 episodes per condition with shared initial seeds.
Its action limits are 300 by default, 600 for Insert HDMI and 500 for Lift
Bottle. These describe the report design. For any archived observation, use
the [model pins](paper-model-versions.md) and recorded protocol for that task.

| Question | Report | Released historical counts |
| --- | --- | --- |
| What is covered? | 29 model–task pairs × 15 conditions, 435 cells | 30 pairs × 15 conditions, 450 cells |
| Which VTLA model? | Seven tasks, excluding Lift Bottle. Checkpoint attribution remains open. | Locally trained mixed8, train759 step 160000, eight tasks |
| What is the denominator? | 100 planned per cell | Accepted groups per task. VTLA planned 20 per task. Some cohorts are incomplete. |
| How long does F6 persist? | Fast and slow recovery constants 1.2 s and 2.4 s | 10 s and 20 s in all four frozen model records |
| Can a table be regenerated? | Source runs for the report matrix remain unresolved | Integer successes and accepted counts support the [snapshot metrics](snapshot-metrics.md) |

**Why F6 matters.** Longer recovery can carry a previous contact into the
next one. Equal mixing weights and rise time do not remove this difference.
The appendix and the recorded runs require separate attribution until the
original run configuration is identified. Neither the numbers nor the
configuration in the historical archive have been adjusted to force a match.

Use `report_task_subset` to isolate the effect of removing the extra task
and `shared_five` to compare the same task names across models. These filters
leave the archived weights, seeds and F6 exposure unchanged. A report-level
claim still requires the actual checkpoint, outcomes, seed list and protocol
for each row. A vision-only policy trained without touch is a separate
baseline from A1, which withholds touch from a policy trained to use it.
