# Noise contract 模板

所有 JSON 都是待绑定 task/cohort/reference 的显式输入；保留文件不代表允许启动对应
实验。统一使用 `materialize_noise_contract()` 编译，CLI／batch preparation 必须提供
`--contract`。不创建可变的 `current.json` 别名，不自动升级已冻结 manifest。

2026-11-06 用户指定后续正式实验只使用 v5-response-v2 / S5 / index-1，完整噪声
对齐 N0 60Hz / ACT 120Hz 冻结基准。`prepare_noise_batch.py` 已加入新批次门禁；
其他模型准备器须接入相同校验。下表其他模板仅说明历史能力，不构成当前实验选择，
见 [统一扰动基准](../../docs/noise-baseline.md)。

| 模板 | 定位 |
|---|---|
| [mechanism_driven_v5_response_v2.json](mechanism_driven_v5_response_v2.json) | 当前批准基准：F3 raw RGB scar、F6 完整 raw rest residual，无 current marker 回填；对应既有 N0/ACT 冻结噪声来源 |
| [mechanism_driven_v5_response_v1.json](mechanism_driven_v5_response_v1.json) | 本地 F2/F7 修订：F2 核心 raw rest、F7 固定饱和平台，统一处理区域内 marker；其余 12 类与 v5 一致，未部署 |
| [mechanism_driven_v5.json](mechanism_driven_v5.json) | 本地新版、尚未部署；index-1 / dense60Hz；F3 更宽附着边界、F5 宽 taper、C2 增强、T1/T3 变周期；F4 50–90%、A2 85%；F7/C1/A1 不变 |
| [mechanism_driven_v4.json](mechanism_driven_v4.json) | 本地新版、尚未部署；index-1、N0 dense 60Hz、F3 attached boundary、F4 50–90%、A2 85%、T1/T3 96–168 帧 |
| [mechanism_driven_v3_f3_pronounced_f4_dynamic50_80_a2_60_index1.json](mechanism_driven_v3_f3_pronounced_f4_dynamic50_80_a2_60_index1.json) | 既有批次使用的冻结来源；14 类 index-1，F3 pronounced，F4 动态 50–80%，A2 目标 60%；不随本地新版升级 |
| [mechanism_driven_v3_f3_pronounced_f4_dynamic50_80_a2_60.json](mechanism_driven_v3_f3_pronounced_f4_dynamic50_80_a2_60.json) | 保留的 index-5 来源模板；此前动态 F4 视频与离线证据对应此版本 |
| [mechanism_driven_v3_f3_pronounced_f4_70_a2_60.json](mechanism_driven_v3_f3_pronounced_f4_70_a2_60.json) | 保留的中间 variant；F4 固定 70%，A2 目标 60% |
| [mechanism_driven_v3_f3_pronounced.json](mechanism_driven_v3_f3_pronounced.json) | 保留的 F3-only 强化 variant；不启用动态 F4 |
| [mechanism_driven_v3.json](mechanism_driven_v3.json) | 保留的基础 v3；F3 原 7.5% 包络，F4 静态 |
| [mechanism_driven_v2.json](mechanism_driven_v2.json) | 历史 v2 机制兼容模板 |
| [mechanism_driven_v1.json](mechanism_driven_v1.json) | 历史 v1 机制兼容模板 |
| [s5_index5_availability_v1.json](s5_index5_availability_v1.json) | 历史 index-5 availability 模板 |
| [s5_index0_availability_v1.json](s5_index0_availability_v1.json) | 历史 index-0 兼容模板；不是当前复现入口 |

本地 v4 与既有 index-1 模板都统一固定 `start_index=1`，保留 S5 和 F1 六帧 ramp。按零基编号，第 0 帧
不注入故障，14 类故障窗口均从第 1 帧开始；不抽样 `[0,1]`，Clean 始终不注入。
接触门控和各机制的动态过程保持，不表示所有故障在第 1 帧都有可见变化或已满强度。
以下数值仅描述既有 v3：F3 pronounced 的最大弯曲
包络／加载／释放为 0.18／0.12s／0.60s；F4 固定 50% core，外围最多增加 30%，
`dose=0.8` 表示最大面积包络。A2 的 60% 对应完整计划窗口的目标，不能按提前终止
的实际长度重新分配。

历史 v3 index-1 合同只更改 onset 和对应来源身份；其余参数逐项保持原 index-5 模板。
改变 onset 会改变暴露窗口及其派生时序，因此生成新的 manifest hash，不能拼接旧结果。
不同 variant 会改变有效暴露，不是等剂量对照。历史合同、hash 和结果保持原样；
新实验需独立冻结输入与 execution lineage。详见 [v3 机制说明](../../docs/dynamic-noise-v3.md)
和 [仓库指南](../../README.md)。

本地 v4 的新机制、时钟修正、计划窗口剂量与验收边界见
[v4 说明](../../docs/dynamic-noise-v4.md)。它不是正在运行批次的热更新，也不是等剂量替换。

v5 使用独立 schema v7 与 profile，不改写 v4；实际参数及与 v4 比较的限制见
[v5 说明](../../docs/dynamic-noise-v5.md)。所有增强参数是工程假设，不是硬件标定。

F2/F7 的独立 registry 修订沿用 schema v7、v5 时钟与动态计划，不新增调度层，
见 [response-v1 说明](../../docs/optical-response-v1.md)。旧 v5 manifest 仍执行旧算法。

F3/F6 的 `optical_raw_response_v2` 同样沿用 schema v7，不改历史 registry。
见 [response-v2 说明](../../docs/optical-response-v2.md)。N0 输入的固定 uint8/255
归一化是单独的模型输入 revision，不隐式改变旧 batch；新来源的准备和校验方式见
[N0 归一化](../../docs/n0-input-normalization.md)。
