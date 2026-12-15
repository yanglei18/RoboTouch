# 四模型既有实测结果与证据边界

RobTouch 的 [离线统计入口](snapshot-metrics.md) 从下述历史计数重算指标。
本文保留 2026 年 11 月归档说明。文稿主表另取 11 月 16 日经作者更正的整数百分比矩阵。
其上游实验批次、逐格分母和模型权重仍待确认。该矩阵不参与本仓库的统计。

本页交付已有汇总的紧凑副本，不代表最终完成状态，也不授权启动或补跑实验。仅转换既有 CSV / metrics 快照；未重新统计实验库，未读取逐条件原始 rollout，未进行远端查询、实验、测试或额外审计。

## 快照范围

所有百分比均为本地已 accepted 组的实测结果。每个 accepted 组含 Clean + 14 faults；同一模型、同一任务的 15 个条件使用相同 accepted 分母。未 accepted 组不计为失败，不补零。

| 模型 / 实际结果身份 | 快照时点（UTC+8） | 任务数 | accepted / 计划组数 | 未 accepted | Clean 宏平均 % | 14 faults 宏平均 % |
| --- | --- | ---: | ---: | ---: | ---: | ---: |
| N0-TWAM | 2026-10-26 20:42:42 | 8 | 790 / 800 | 10 | 70.0278 | 64.7946 |
| ACT | 2026-10-28 10:56:33 | 8 | 793 / 800 | 7 | 35.5376 | 21.7063 |
| FTP-1 | 2026-11-12 累计快照 | 6 | 527 / 600 | 73 | 59.0474 | 45.9371 |
| N0-VTLA mixed8 | 2026-11-15 10:23:09 | 8 | 135 / 160 | 25 | 52.1354 | 51.0975 |

前三模型由 `reports/robustness-v5-response-v2-20261112` 汇总提供；目录日期不是各模型统一采样时间。FTP-1 的 527 由该报告所述历史 175 + 后续源 ledger 352 构成，本次没有重新计数 ledger。N0-VTLA 是自训 mixed8 快照，尚不能认定与论文 Published clean 使用相同权重。其当时状态为 accepted 135、blocked 10、finalizing 6、retryable 3、running 6；这些是历史状态，不代表当前运行状态。

宏平均对每个任务等权；Noise 对各任务的 14 个故障条件等权。微平均按 accepted 条件数加权，见 CSV。FTP-1 只包含冻结的六任务，不含 `grasp_classify`、`insert_HDMI`；因此不能把本表直接作为四模型相同任务、相同 seed 的排名。未计算共同 seed 结果或显著性检验。

## 可读取的小型结果文件

- [measured-task-condition.csv](../examples/reproduction/results/measured-task-condition.csv)：450 行实测任务×条件记录，包含成功次数、accepted 分母、计划组数、SR%、快照和来源编号。
- [measured-task-matrix-percent.csv](../examples/reproduction/results/measured-task-matrix-percent.csv)：32 行（四模型×八任务），列为 Clean、F1–F7、T1–T3、C1–C2、A1–A2；故障均为 S5。FTP-1 不在冻结子集的两个任务保留空值。`partial_snapshot` 表示尚有未 accepted 组。
- [measured-model-summary.csv](../examples/reproduction/results/measured-model-summary.csv)：组数、缺口、Clean / Noise 宏平均和微平均。
- [provenance.json](../examples/reproduction/results/provenance.json)：源汇总的相对路径及 SHA256、上游来源哈希、快照时点、N0-VTLA task protocol SHA256、导出 CSV 哈希和限制说明。

长表列名为 `model,task,condition,n,successes,sr_pct,planned_groups,snapshot,evidence_type,source_id`；`sr_pct = 100 × successes / n`，`n` 为该任务该条件的 accepted 分母。`planned_groups` 只说明计划规模，不用作成功率分母。任务未完成不等于该任务所有条件缺失；当前文件给出已经 accepted 的部分。矩阵空值表示无该任务的冻结子集结果，不能转换为 0。

冻结 protocol 的 `evidence_tier=engineering` 保持原义。这里的 accepted 是既有调度/汇总验收状态，不据此提升为独立 live-rollout 资格，也不证明全部原始证据仍在。`measured_accepted_snapshot` 仅表示这些数值来自既有实测汇总，而非论文 Clean 换算。

统一合同为 `examples/protocols/mechanism_driven_v5_response_v2.json`，SHA256 为 `e2b0346fff4a8f1b5b49d164438ed18e9e3308df39356ed209dac0d57a11ec2c`。task protocol 哈希对应任务派生配置，不等于统一合同文件哈希。此处结果文件不替代完整冻结 manifests、模型权重或执行配置；执行规则见 [noise-baseline.md](noise-baseline.md)。

## 与论文 Clean 归一化换算分开

上述四个文件仅包含实测 accepted 快照。既有 `official-clean-normalized-excel`、N0-VTLA `official-clean-projection` 及其负下降率处理版本属于条件性换算：将本地相对下降率映射到论文 Clean 基准。**Noise 为换算值，非实测。** 73% 等论文基准或推算数字不作为本交付的实测结果。

换算依赖跨权重/模型相对响应可迁移的假设；Clean=0 时比例无定义，结果大于100%也不能解释成有效成功率。N0-VTLA mixed8 的 `lift_bottle` 快照 Clean 为 0/14，因此该任务不能形成有效的 Clean 比例换算。实测率本身仍可正常列出。

## 原始证据删除后的复现限制

既有 `permanent-deletion-20261115` 回执记录：2026-11-15 14:40:46 UTC+8，A800 指定的24个批次、63个精确工件目录已永久删除。范围包含其中正式 accepted 原始输出、逐帧/视频证据及失败原始工件；这不是实验成功完成，也无法通过本次删除操作恢复。

该回执明确：目录之外的小型 ledger、配置、汇总、代码、权重、本地素材和 H800 工件不在此次删除范围。但这并不能证明任一模型的完整原始证据已经保留或可以公开下载。本交付保存汇总和来源哈希，不能重建被删逐帧输入、视频或完整原始 result/group_result；不得宣称读者仅凭这些 CSV 就能独立重新验收全部 accepted 组。

精确删除范围由本地 `permanent-deletion-20261115/delete-payload.json` 定义，完成依据为 `final-deletion-receipt.json`；本页在 provenance 中引用该完成回执及说明的哈希，不复制内部主机信息或删除脚本。本次没有再执行删除。
