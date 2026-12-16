# Model code and checkpoint versions

This summary uses existing metadata. [model-lineage.json](../../examples/reproduction/model-lineage.json) includes full hashes for the assets and original evidence files. Missing versions remain unidentified. Checkpoint names alone do not establish versions. Upstream sites were not consulted and assets were not downloaded again.

Framework archive SHA256 hashes, Git commits, model code revisions and weight revisions identify different artifacts. These records cover part of the history and do not map each accepted group to a worker version.

## N0-TWAM

[Archived campaign ID](../../examples/reproduction/model-lineage.json#L15)

**Sampling record** `"60hz_frozen_parent"`

| Task | checkpoint / step | checkpoint SHA256 | Model code commit |
|---|---|---|---|
| grasp_classify | Filename unknown | `40dd6c5f1506c938ce73ba0ffb0bdae402cc03e8a3bf0d9123dec8b9028c100b` | `c43a2160dd31c449d92b28eab52c0e2f09e4738a` |
| insert_HDMI | Filename unknown | `40dd6c5f1506c938ce73ba0ffb0bdae402cc03e8a3bf0d9123dec8b9028c100b` | `c43a2160dd31c449d92b28eab52c0e2f09e4738a` |
| insert_hole | Filename unknown | `40dd6c5f1506c938ce73ba0ffb0bdae402cc03e8a3bf0d9123dec8b9028c100b` | `c43a2160dd31c449d92b28eab52c0e2f09e4738a` |
| insert_tube | Filename unknown | `40dd6c5f1506c938ce73ba0ffb0bdae402cc03e8a3bf0d9123dec8b9028c100b` | `c43a2160dd31c449d92b28eab52c0e2f09e4738a` |
| lift_bottle | Filename unknown | `40dd6c5f1506c938ce73ba0ffb0bdae402cc03e8a3bf0d9123dec8b9028c100b` | `c43a2160dd31c449d92b28eab52c0e2f09e4738a` |
| lift_can | Filename unknown | `40dd6c5f1506c938ce73ba0ffb0bdae402cc03e8a3bf0d9123dec8b9028c100b` | `c43a2160dd31c449d92b28eab52c0e2f09e4738a` |
| pull_out_key | Filename unknown | `40dd6c5f1506c938ce73ba0ffb0bdae402cc03e8a3bf0d9123dec8b9028c100b` | `c43a2160dd31c449d92b28eab52c0e2f09e4738a` |
| put_bottle_in_shelf | Filename unknown | `40dd6c5f1506c938ce73ba0ffb0bdae402cc03e8a3bf0d9123dec8b9028c100b` | `c43a2160dd31c449d92b28eab52c0e2f09e4738a` |

| Archive role | Archive SHA256 |
|---|---|
| campaign_manifest_recorded_archive | `edd61a0e4f31ea2a663016d87d8cc80e3ec9c4b86214e99f92cfb83b0156bd04` |
| later_controller_deployment_archive | `908654276a52021792c50bf8612663023b0eb128ea8a604c9d3f7d6a950238fc` |

The selected records identify no public download repository for the weights.

No public download revision was identified.

All task protocols retain their original `evidence_tier=engineering` classification. None were reclassified as `live`. The JSON lists configuration, statistics, normalizer, encoder, calibration and original protocol pins for each task.

The eight tasks share weights. Normalizers, prompts and serving bundles may differ by task. Use the pins recorded for each task.

**Unavailable items**

- Per-accepted-group source mapping
- Public redistributable complete execution bundle
- Verified public weight download/redistribution permission
- Checkpoint filename/repository/public revision in selected metadata

## ACT

[Archived campaign ID](../../examples/reproduction/model-lineage.json#L468)

**Sampling record** `"physical_60_to_120hz_v1"`

| Task | checkpoint / step | checkpoint SHA256 | Model code commit |
|---|---|---|---|
| grasp_classify | policy_last.ckpt | `0220023a804f418cf247e84f76d7f4b9280220d605c25b4521987af84ef17576` | `05bcd3edb92237107efa40105292a24f1a9fd761` |
| insert_HDMI | policy_last.ckpt | `05893cadc6700904b3fed144ed234e7adf4e057a1b37d6474209f078ab03427f` | `05bcd3edb92237107efa40105292a24f1a9fd761` |
| insert_hole | policy_last.ckpt | `f0110759fe9a7d2a09fca033aa9b32045732ee25ba721a94b93c4b8305379c7d` | `05bcd3edb92237107efa40105292a24f1a9fd761` |
| insert_tube | policy_last.ckpt | `6260aa3f5e4e89089099e89912dddda7ddd2eb1979efd6186835826f1feddb39` | `05bcd3edb92237107efa40105292a24f1a9fd761` |
| lift_bottle | policy_last.ckpt | `a6d5d8c0513357fdbafa1cc658cde03770d434a0dd08993697203e89b0f5d14a` | `05bcd3edb92237107efa40105292a24f1a9fd761` |
| lift_can | policy_last.ckpt | `524eec391e404ddeca28e753eab31a5e3b17f633f8dff0310266726461e9358c` | `05bcd3edb92237107efa40105292a24f1a9fd761` |
| pull_out_key | policy_last.ckpt | `2973ec8eb78beba9b1a636783921935470be051a675538d63b4fe2c5fd416404` | `05bcd3edb92237107efa40105292a24f1a9fd761` |
| put_bottle_in_shelf | policy_last.ckpt | `f46fdc26bc52ee0e5580c86c09291ee32eb50a5b9b56f555f35b25e40bdd2ce0` | `05bcd3edb92237107efa40105292a24f1a9fd761` |

| Archive role | Archive SHA256 |
|---|---|
| campaign_manifest_recorded_archive | `879d07ffb0979dc8af6c0ac2fb25dd5be74f1d2a8558b12f4f1f4d7019153d13` |
| later_publication_validation_controller | `719b7a724878f6c860db12927d03ee04908000ce00db9eed00013a8936207d11` |

The selected records identify no public download repository for the weights.

No public download revision was identified.

All task protocols retain their original `evidence_tier=engineering` classification. None were reclassified as `live`. The JSON lists configuration, statistics, normalizer, encoder, calibration and original protocol pins for each task.

**Unavailable items**

- Per-accepted-group source mapping
- Public redistributable complete execution bundle
- Verified public weight download/redistribution permission
- Public checkpoint repository/revision in selected metadata

## FTP-1

[Archived campaign ID](../../examples/reproduction/model-lineage.json#L916)

**Sampling record** `"native_120hz_act_manifests_copied_without_retiming"`

| Task | checkpoint / step | checkpoint SHA256 | Model code commit |
|---|---|---|---|
| insert_hole | FTP1_UniVTAC_insert_hole_expert_gsmall_ftp1 / 19999 | `bd6a75220a5c7de5e9704b898e204ad4b259e38660c6a25e34802ef432025e10` | `89fa681d6c014cce28300946b7526db808e0b1c1` |
| insert_tube | FTP1_UniVTAC_insert_tube_expert_gsmall_ftp1 / 19999 | `b6ee8109ca9e9d780e6f2630b8f3a37a6eca5d883430e8a26a401c880704199b` | `89fa681d6c014cce28300946b7526db808e0b1c1` |
| lift_bottle | FTP1_UniVTAC_lift_bottle_expert_gsmall_ftp1 / 19999 | `87534dd13263481b12daa303c12291cf2e72e07266f7d3056aad58f9426fe35a` | `89fa681d6c014cce28300946b7526db808e0b1c1` |
| lift_can | FTP1_UniVTAC_lift_can_expert_gsmall_ftp1 / 19999 | `1ac648344041cfee74a13c4d81d9dac5d989fa38fc127869825bc8652ecb5484` | `89fa681d6c014cce28300946b7526db808e0b1c1` |
| pull_out_key | FTP1_UniVTAC_pull_out_key_expert_gsmall_ftp1 / 19999 | `e369066d7ee272d6fe405d7b64a11c03e8b927ad7347ec5ba978f5609c14c9c5` | `89fa681d6c014cce28300946b7526db808e0b1c1` |
| put_bottle_in_shelf | FTP1_UniVTAC_put_bottle_expert_gsmall_ftp1 / 19999 | `7a5ba5b292f3ae1836437e3da5e46a29bb2e0be612a50430315effb35b41f656` | `89fa681d6c014cce28300946b7526db808e0b1c1` |

| Archive role | Archive SHA256 |
|---|---|
| campaign_manifest_recorded_archive | `0bf900ea37efc0982958a8789b318e7144e4a2a7773e1aaa1e89410e4e1aec55` |
| reset_session_controller_handoff | `0bf900ea37efc0982958a8789b318e7144e4a2a7773e1aaa1e89410e4e1aec55` |
| endpoint_worker_base_source | `e116a135bcc9e6065cf612ba4254d88a279ed842f33ff458fc61c44180c5f658` |
| endpoint_worker_archive | `541d0da59e824e7507519a09023840e356b86687b119de989718051ca2e66c61` |

**Weight repository** `MJJJJ1064/ftp1_univtac_finetune`

**Weight revision** `620ac69b4fffd2341300cfef1b1d224d56710ed3`

All task protocols retain their original `evidence_tier=engineering` classification. None were reclassified as `live`. The JSON lists configuration, statistics, normalizer, encoder, calibration and original protocol pins for each task.

These are the official six-task checkpoints at step 19999. The earlier locally trained joint8 checkpoint at step 159999 belongs to a separate run. The execution model ID is `ftp1_policy` and the reproduction selector is `ftp1`.

**Unavailable items**

- Per-accepted-group source mapping
- Public redistributable complete execution bundle
- Verified public weight download/redistribution permission

## N0-VTLA mixed8

[Archived campaign ID](../../examples/reproduction/model-lineage.json#L1493)

**Sampling record** `"independent_tactile_60hz_action10hz_v1"`

| Task | checkpoint / step | checkpoint SHA256 | Model code commit |
|---|---|---|---|
| grasp_classify | model.safetensors / 160000 | `412dc5591ab8c92644291e87311fcd28bd87cc1c91762d6dcd896eac289543c3` | `03a0ce4d7091ca2354864796770715aa212601b7` |
| insert_HDMI | model.safetensors / 160000 | `412dc5591ab8c92644291e87311fcd28bd87cc1c91762d6dcd896eac289543c3` | `03a0ce4d7091ca2354864796770715aa212601b7` |
| insert_hole | model.safetensors / 160000 | `412dc5591ab8c92644291e87311fcd28bd87cc1c91762d6dcd896eac289543c3` | `03a0ce4d7091ca2354864796770715aa212601b7` |
| insert_tube | model.safetensors / 160000 | `412dc5591ab8c92644291e87311fcd28bd87cc1c91762d6dcd896eac289543c3` | `03a0ce4d7091ca2354864796770715aa212601b7` |
| lift_bottle | model.safetensors / 160000 | `412dc5591ab8c92644291e87311fcd28bd87cc1c91762d6dcd896eac289543c3` | `03a0ce4d7091ca2354864796770715aa212601b7` |
| lift_can | model.safetensors / 160000 | `412dc5591ab8c92644291e87311fcd28bd87cc1c91762d6dcd896eac289543c3` | `03a0ce4d7091ca2354864796770715aa212601b7` |
| pull_out_key | model.safetensors / 160000 | `412dc5591ab8c92644291e87311fcd28bd87cc1c91762d6dcd896eac289543c3` | `03a0ce4d7091ca2354864796770715aa212601b7` |
| put_bottle_in_shelf | model.safetensors / 160000 | `412dc5591ab8c92644291e87311fcd28bd87cc1c91762d6dcd896eac289543c3` | `03a0ce4d7091ca2354864796770715aa212601b7` |

| Archive role | Archive SHA256 |
|---|---|
| campaign_manifest_recorded_archive | `f1ff403496ad74b1c882497e1a49a306ba9b4583af6b42e6499af2fb3c462f13` |
| additional_topology_preparation_source | `f1ff403496ad74b1c882497e1a49a306ba9b4583af6b42e6499af2fb3c462f13` |

The selected records identify no public download repository for the weights.

No public download revision was identified.

All task protocols retain their original `evidence_tier=engineering` classification. None were reclassified as `live`. The JSON lists configuration, statistics, normalizer, encoder, calibration and original protocol pins for each task.

This checkpoint comes from local mixed8/train759 training at step 160000. The official release covers only a subset of tasks. The pretrained initialization is a separate checkpoint.

**Unavailable items**

- Per-accepted-group source mapping
- Public redistributable complete execution bundle
- Verified public weight download/redistribution permission
- Original training-run public location and weight download revision

