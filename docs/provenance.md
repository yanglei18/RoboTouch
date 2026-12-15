# 来源与证据范围

本记录起草于 2026-10-11，2026-10-14 补齐保留的迁移记录与独立 Git 提交链。
它说明源码身份和已知历史，不构成独立版权核验、上游许可审计或外部模型发布授权。

## 可复现的当前起点

独立 Git 初始提交为 `bd34be80f26eb5bc815b02abaddb9cde59fa5951`，
tree 为 `3d0ec28306d21895d0442b6781394303701ee6c6`，提交说明为
`chore: establish clean standalone baseline`。本次开源准备的后续改动应通过此后 Git
diff／提交追踪；该 SHA 并非最终候选包的身份，也不是原始上游 revision。

可在保留 Git 历史的 checkout 中检查完整文件目录和指定文件字节：

```bash
git ls-tree -r bd34be80f26eb5bc815b02abaddb9cde59fa5951
git show bd34be80f26eb5bc815b02abaddb9cde59fa5951:src/robotactile/kernel/constants.py
```

包版本 `0.1.0a3` 曾被多个本地源码状态沿用，不能唯一标识当前代码。
分发候选应记录准确 Git SHA、未提交 diff 状态和 wheel／sdist 的 SHA256。

## 独立仓库的演进链

以下提交均保留在本仓库历史中，可直接用 `git show <SHA>` 阅读；不需要旧工作区。
说明按提交范围记录，不把一次提交等同于一次通过验证的 release。

| 提交 | 本地演进范围 |
|---|---|
| `bd34be80f26eb5bc815b02abaddb9cde59fa5951` | 独立源码基线、已有 kernel／adapter／控制实现 |
| `811230749344eb62edbe65391765b7fe3c8bd327` | 可移植配置、来源／发布文档与 CI 定义 |
| `427352b1876e2daae8bcf998c66f5ad65126c48b` | 控制 RPC 与容量锁等待整理 |
| `369322c83fcd57de5f4ef493d0bd8452b6610272` | 动态 noise 响应及 uint8 归一化基线 |
| `560bad848dfd0ff0889c5828c70d791f5b5e22ba` | 监控、部署入口和相关控制层修正收拢 |
| `1162c1f2e8a3d8b16a77bad66f73e684d2ac9e46` | 开源准备、publication 计账与独立节点采集基线 |

本轮从 `1162c1f` 继续整理，新增文档和控制模块拆分由后续获授权的本地基线提交收录，
未对外发布。交接要绑定实际包含这些改动的 commit，不能仅引用上表最后一行。
追踪某个文件时使用 `git log --follow -- <path>` 和 `git show <SHA>:<path>`；
这些命令只能说明已有 Git 历史，不能补造初始提交之前缺失的来源。

## 已核对的历史证据

以下路径相对于维护者工作区的 `paper/`，是可定位的本地历史证据，**不是安装或阅读
本仓库所需的文件**，也不随包分发。归档仅计算了 SHA256，没有执行归档代码或恢复旧配置。

| 证据 | SHA256 | 范围 |
|---|---|---|
| `RoboTactile-next-artifacts/restore-oct04-20261010-v1/source-20261004.tar.gz` | `ab6e6702d6855b144d0e79953dc9e77ed0176f42685984a3c529aa7ede96c055` | 2026-10-10 恢复记录引用的 2026-10-04 runtime 源包；对应 README 记载 183 个文件，未包含 migration、完整测试或文档 |
| `RoboTactile-backups/20261007-202316-RoboTactile-next-0.1.0a3/RoboTactile-next.tar.gz` | `47d446387465a352afaf5ba44f90bbf03191dd15164ce5fe1376231c881f3a58` | `BACKUP-MANIFEST.json` 记载 426 个文件的本地快照，包括 migration；该文件数是历史记录，未在本次重新展开验证 |

恢复说明解释了当前树为何缺少原 migration 目录；它不证明恢复后的所有编辑均有原始
逐文件来源链。后续开发和清理形成了上述独立 Git 基线。

## 历史 source maps 的部分覆盖

在 `RoboTactile-backups/20261010-before-oct04-restore-v1/RoboTactile-next/migration/`
找到了下列六份 JSON。它们记录旧 RoboTactile 路径、目标路径、散列及部分转换记录。
仓库内的 [规范化摘录](provenance/historical-source-map-excerpts.json) 自包含保留各
条目的相对来源／目标路径、源散列、已记录目标散列及初始 Git 字节比较状态，不需要
访问维护者本机即可阅读。摘录不是完整原件：省略转换说明、辅助来源、行范围和其他
元数据；原记录中缺少来源的条目保持 `null`，不补造来源。原件身份由下表散列固定。
现已另外收录六份 map 的[完整 JSON 内容](provenance/historical-source-records.json)，
包含 125 条文件记录及其 `changes`、`additional_sources`、`source_ranges`、
`revisions` 和顶层历史说明（存在这些字段时）。只规范化 JSON 排版，不改写记录。
因此阅读完整迁移说明不再依赖维护者的备份目录。原始散列对应历史原文件字节，
不对应重新排版的内嵌 JSON。摘录仍保留初始 Git 字节比较结果，完整记录负责转换细节。
记录内 `validation`、`quality_cleanup` 和旧 `runs/` 路径仅描述当时工作，
不代表本轮运行过检查，也不保证相关私有工件公开可下载。
本次逐项将目标路径在初始 Git 提交中的 SHA256 与历史 `target_sha256` 或
`revisions[].target_sha256` 比较，得到以下结果；未重新核验旧项目源文件字节。

| 历史记录 | 条目 | 匹配历史目标字节 | 目标存在但字节不同 | 当前基线缺少目标 |
|---|---:|---:|---:|---:|
| `kernel-source-map.json` | 35 | 16 | 15 | 4 |
| `model-resources-source-map.json` | 12 | 12 | 0 | 0 |
| `model-source-map.json` | 29 | 20 | 0 | 9 |
| `n0-deployment-source-map.json` | 3 | 3 | 0 | 0 |
| `request-source-map.json` | 5 | 4 | 1 | 0 |
| `univtac-backend-source-map.json` | 41 | 26 | 0 | 15 |

上述是各 map 的条目数，不能相加解释为当前源码覆盖率，且不代表最终工作树状态。
相同字节只证明内容匹配；字节差异不自动表示不当来源，也不能据此声称原始来源已核验。
新文件、未记录的转换和缺失目标不在这份历史映射的完整保证范围内。

供后续恢复核对的六份 map 本身 SHA256：

```text
571a2f3a27a8db9b472930c3bd804dd8e5bfd36822c05ea1942ac14ac8460f57  kernel-source-map.json
b72d8cdcac1748308f8598d5cd89ccd9f104eab172b0412c6f0e75ae7915f1a2  model-resources-source-map.json
86560532b1624a133ecb27d848005a5065a2af439818f7e26925f9d0bcbc2d24  model-source-map.json
97f7bb83cd7aa81fe154376d2de54e70888f4ba48cf2a691cf9cfe511a4d5629  n0-deployment-source-map.json
b57c882e90403e388df4c1ccb5d565c7e75be7ce6d1cd2d07551d20d42199767  request-source-map.json
66fba3c0f9834e667e366780621809f4e5185367551e19de1e9e5ee353ad8da7  univtac-backend-source-map.json
```

## 声明与后续维护

### 本轮控制模块的直接来源

`controller_supervision.py` 的 `_LocalSupervision` 来自 `1162c1f` 的
`src/robotactile/controller.py` 同名类；`controller_reporting.py` 来自同文件的
`BatchController._attempt_status`、`_cleanup_status`、`_completion`。
本轮迁移保留方法体，调整所在模块、类型注解和委托入口；未引入第三方实现。
旧 `_LocalSupervision` 导入路径与三个 `BatchController` 方法保留，状态汇总仍由
原 `snapshot()` 按原事务和缓存顺序调用。没有新增调度服务、数据库 schema 或恢复权限。
另在现有 batch service 状态中记录 `fleet_path`，使包内 GPU collector 能直接跟随
公开启动入口；原 `operations/fleet_channels.py:active_fleet()` 保留旧 receipt 回退。
这两处是本轮本地实现的监控声明衔接，不改变 worker 执行、实验参数或 ledger 写入。

### 如何解释来源缺项

六份 map 的内容现已完整保留，但它们本身只覆盖早期树的一部分；`source: null`、
未记录的转换和初始基线前的缺失历史不能凭文档还原。独立基线之后由 Git 记录变更。
上游代码、权重和模拟器仍不随本仓库分发，具体边界见
[第三方声明](../THIRD_PARTY_NOTICES.md)。可复现部署的输入交接项见
[复现指南](reproducible-deployment.md)，不能用代码 provenance 代替模型和数据版本。

### 2026-10-14 已提交基线 `1162c1f`

整理前的最近本地提交为 `560bad8`（`refactor: consolidate monitoring and deployment entrypoints`）。
其后的控制层与监控修正来自该提交之后的工作树，已由 `1162c1f` 统一收录；
不能把旧提交或历史包版本 `0.1.0a3` 当作这些修正的完整来源身份。
本轮保留这些改动，没有回退 kernel、协议模板或历史工件。

`operations/monitor_channel.py` 来自本项目只读 GPU 采集链路的后续开发：每节点拥有
独立持久 SSH 连接，与 fleet-owned maintenance channel 的用途分开。其调用者及 UI
保留最后成功样本和原始时间戳，错误或陈旧样本不作为当前空闲卡统计。
控制层继续沿用原有 controller、Publisher 和 ledger；终态包归档计账与 GPU 执行槽
分离，不新增调度服务，也不迁移或重写原 accepted 行。

本轮只收拢文档、补齐编辑／源码包排除约定、修正采集入口描述及采集模块的 import 排列。
该次整理没有运行测试、构建、服务器部署或实验操作；未来分发候选须绑定收录其后变更的
实际 Git commit 和对应包散列。私有控制发布归档、一次性修复脚本和执行 receipt
保留在代码树外，不进入源码包，也不作为第三方许可授权。

### 2026-10-13 监控与操作入口收拢

`src/robotactile/dashboard/` 从同项目旧 `RoboTactile` 的
`scripts/paper_experiments/dashboard_coordinator.py`、`dashboard_recorded_metrics.py`
及文件式 GPU telemetry 展示代码提取，并收录原战情室的 HTML/CSS/JavaScript。
入口改为本包内导入，中央 cohort 的精确 attempt 选择保持不变；不再依赖旧仓库
Python 环境或 legacy 上游状态服务。现存历史批次和媒体通过显式外部配置读取，不入包。

`src/robotactile/operations/` 的只读 GPU 采集和 fleet channel 复用来自同项目
100-rollout 批次的 `*-inputs/gpu_collect.py`、`fleet_channels.py` 及先前 NVML
采样实现；移除批次、用户目录和节点的硬编码，正常部署仍使用已有 `deploy` 与
`batch-serve`。一次性故障修复脚本、过程日志与 receipt 留在原工件位置，不作为
可复用源码导入。本次迁移不包含外部模型、权重、实验样本或新的第三方运行库。

该本地基线同时收录此前的控制层生命周期、渲染隔离、admission 和
execution/publication 容量分离改动及已存在的相关测试文件。遵照用户要求，本次
没有追加或运行测试、构建和审计；本地提交不等于完成发布资格验证，也不改变运行
批次的 worker archive、科学配置、accepted 记录或重试上限。

[THIRD_PARTY_NOTICES.md](../THIRD_PARTY_NOTICES.md) 保留的 2026-09-28 权限声明、
上游 revision、许可证抓取及 Dream-Tac 文件级问题，均是初始提交已有的历史记载。
本次未独立复核这些声明或访问上游，不应把历史声明改写为当前法律结论。

源码发布可以准确披露上述部分来源链；缺少完整历史映射本身不应被写成所有源码均不可
发布的结论。维护者需对实际分发内容负责，对有具体第三方疑点的文件逐项核对并保留
适用 notices。若将来增加外部代码、权重、数据或 runtime，再为该具体内容记录来源、
revision、许可及分发授权。当前 SHA／hash 不能代替这些检查。
