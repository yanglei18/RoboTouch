# 63f 控制层基线与恢复边界

## 本地开发候选：2026-10-19

本次在 Git 父提交 `44bf0c8` 上收拢已经存在的控制恢复、单节点兼容、失败分类、
ACT 120Hz 派生与只读监控改动。下面的63f记录解释历史来源，不代表当前整个
checkout 与原归档相同。publication 容量门、中央存活恢复等行为以本地源码及
[控制生命周期](control-lifecycle.md) 为准，不混用不同历史版本的功能说明。

源码身份须分别记录：Git SHA 标识本地提交；`source.tar.gz` 的 SHA256 标识
实际部署包；queue、protocol、factory 与 runtime 的 pin 标识某次执行合同。
复现时使用该批次的 manifest／receipt；不能仅凭本地分支名、包版本或63f前缀
推断远端代码。后续查阅本地基线使用 `git rev-parse HEAD` 和 `git show --stat HEAD`。

本轮整理前已冻结的 ACT 120Hz worker/control 包为
`879d07ffb0979dc8af6c0ac2fb25dd5be74f1d2a8558b12f4f1f4d7019153d13`；
本地后续监控时间参数修正不热更新该包。N0 的 worker 与控制部署来源见下文历史记录。
此次提交不重新部署、停止或启动它们，不更改 accepted、科学配置或重试上限。
批次目录、ledger、私有部署声明和完整历史工件继续留在代码树外。

本轮未运行测试、构建或额外审计。恢复版本保留历史 depth 显示缓冲别名行为，
未将触觉输入诊断、blocked 原因或端到端复现标记为已解决；这是开发候选的已知限制。

## 历史本地恢复：2026-10-19

继续按用户要求恢复此前24卡控制基线。控制主流程沿用下述63f及必要兼容，
本次将 `integrations/univtac_backend/factory.py`、`hooks/cadence_ee.py`、
`qualification_runtime.py` 恢复为原始63f归档内容，撤回后来加入的传感器采样
hook、reset堆栈诊断和验收诊断附加消息。单独的 `hooks/sensor_sampling.py`
从当前源码移除，完整副本保留在本次备份与原独立诊断工件中。

这会恢复历史输入实现，包括历史depth显示归一化的缓冲别名行为；不宣称消除了
已知缺陷，也不宣称10个blocked已恢复。未改相机clipping、gel标定或noise参数。
本地只读监控及其失败原因展示保留，不恢复旧本地ledger写入能力。

该次恢复操作未连接服务器、未部署、未启动或重试；当时的服务器选定包由独立部署记录确定。
当前源码保留单节点与唯一writer兼容，**不是整个工作树与原始63f归档逐字节相同**。
没有重置Git、提交、运行测试或额外审计。

回退前完整代码、`.git`及未提交改动备份：
`RoboTactile-backups/20261019-before-24gpu-code-0ChTDB/checkout-with-git.tar.gz`。

## 历史控制层恢复与部署：2026-10-18

按用户授权恢复历史控制主流程，并在后续独立部署授权下安装、选定到11673。
未启动实验、controller 或 worker，未运行测试、lint、smoke 或额外审计。
此文件描述源码与安装状态，不是实际 rollout 或稳定运行证明。

- 原始控制归档 SHA256：
  `63f431253b10e52efd213d4aef027adba6ae4138bdd647fb4c112dda02b30d2b`。
- 复用已有单节点／历史状态兼容包：
  `908654276a52021792c50bf8612663023b0eb128ea8a604c9d3f7d6a950238fc`。
  其来源及逐成员变更记录保留在批次工件的
  `control/restored-63f-single-node-deployment-20261017/prepare-receipt.json`。
- 当前源码是 **63f 主流程加下列必要兼容**，不是字节相同的原始63f发布包。
  不应把归档 SHA 当成当前整个工作树的版本号。

## 恢复内容

controller、publication、artifacts、ledger/retry 主流程已经与上述单节点兼容包
一致，本次不再重写。撤回之后增加的 batch-service HTTP health/recovery 分支、
coordinator 启动读取预算扩展，以及 fleet 的反向通道独立探测／超时保留恢复分支，
恢复兼容包中的原有流程。现有部署入口 `deploy` / `batch-serve` 不变；部署模块与
批量准备入口本来已与该包一致，不复制旧三节点部署声明。

## 必须保留的边界

1. **单节点范围**：活动 fleet 可为冻结 queue 的子集；当前只允许11673的8个冻结
   GPU UUID。10723/10742的历史记录保留，不启用节点。
2. **唯一写入端**：中央服务与 ledger 已迁到11673。保留 `transport=local` 的同机
   launcher 通信，以及 `writer-migrated.json` 拒绝旧本地状态再次写入的保护。
   本地监控的只读同步实现不回退；绝不能以历史 ledger 覆盖服务器现有 ledger。
3. **结果和重试不回滚**：保留已有 operator-recovery 的精确 binding/next_attempt
   解释、accepted 排除与容量 archived 状态兼容。全局和逐组授权都不改写；已执行
   的第4次授权不是第5次授权。790个accepted与全部失败工件保留原处。
4. **现存进程身份与部署兼容**：保留原 control_dir 的 launcher/controller 一致
   选择、已退出 SSH 进程组不误发信号的处理、显式 SSH 配置及 CLI 监控模块按需加载。
   不新增调度层、状态库、worker 重试或数据库迁移。
5. **科学协议与正式worker不回退**：noise、模型、实验配置与全部历史结果保持；
   10月19日仅撤回本地新增输入/诊断实现，不替换远端冻结 worker archive：
   `edd61a0e4f31ea2a663016d87d8cc80e3ec9c4b86214e99f92cfb83b0156bd04`。

上述兼容均复用现有实现，不是新的恢复策略。controller 不重新接入后来拆分的
`controller_publication.py` / `controller_reporting.py` / `controller_supervision.py`；
这些文件未删除，但不属于当前 controller 的主循环。

## 备份与运行边界

本次回退前代码、`.git`、Git暂存状态及未提交文件已备份到仓库外：
`RoboTactile-backups/20261018-before-63f-control-Yuv2sE/checkout-with-git.tar.gz`。
环境、缓存和指向外部历史产物的 `runs` 不复制；原目录与目标均未移动或删除。
备份目录中的 `rollback-manifest.json` 记录本次三个控制文件的前后哈希。

## 11673部署记录：2026-10-18

后续部署包 SHA256：
`f920aa4ff09fe0b2dc51c80f9a029ef020cc433dd4553473346616523c1a0920`。
该包以已有迁移归档为载体，只替换回退控制层中实际不同的
`batch_service.py`、`cli.py`、`coordinator.py`、`fleet.py`；其余归档内容保留。
旧部署目录保留，新包安装到独立的 content-addressed 目录。

在中央服务已终态、四个控制锁均空闲时，使用公共部署接收入口安装，并只更新
服务器 `central-11673-20261018/fleet.json` 中11673的首个控制源码路径。
fleet仍为单节点 `transport=local`；未启动进程或改变其他节点状态。
原fleet备份、新包、未来启动声明及安装收据保留在服务器同目录下的
`rollback-control-f920aa4ff09fe0b2/`，本地对应记录在本批次工件的
`control/central-migration-11673-20261018/rollback-control-f920aa4ff09fe0b2/`。

部署前后790个accepted原行哈希一致，attempt总数仍为866；queue、node plan、
recovery和operator授权文件均未改动。服务器仍是唯一ledger写入端，本地
`writer-migrated.json`保护和dashboard只读远端快照配置均保持原字节。
部署没有启动第5次重试，也没有开展运行验证。历史启动收据不被改写为新包运行证据。

历史24卡记录不能保证当前环境持续满载，更不能证明 reset 或缺少光学接触响应的
noise 已恢复。此次回退也不赋予重试权限，不改变验收门槛。
