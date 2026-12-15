# Formal mechanism-driven noise

> 历史 v1 实现说明，保留用于冻结工件重放。当前选定模板见 [mechanism-driven v3](dynamic-noise-v3.md)，下述“当前/唯一”均指本文件原 v1 交付时点。

当前源码只有一套动态实现：`mechanism_driven_v1`。旧候选
`bounded_correlated_v1` 已删除，不提供回退或运行时切换。现有静态
operator 仍承担 A1/F4/F7/C1/C2 和历史静态工件的解析；不是第二套动态实现。
本地代码变更不等于服务器已部署、实验已运行或硬件分布已标定。

## 公共入口与冻结合同

`materialize_noise_contract()` 接受正式 schema
`robotactile_shared_noise_contract_v3`，对 F1/F2/F3/F5/F6/A2/T1/T2/T3
固定编译正式机制，不需要每个条件再选开关。其他五类不加动态字段。
示例为 `examples/protocols/mechanism_driven_v1.json`；其 index-5/ramp/base
条件继承现有示例，只是一个待绑定 task/cohort/reference 的配置模板，不是启动授权。
支持已有 `start_index=[0,1]` 的一次性 task/seed 抽样，不在每帧重新抽 onset。

v2 静态合同不自动升级；已冻结实验和历史结果不改写。新实例包含机制版本、
seed、时间基准、驱动说明、边界、初始化、reset、缺失驱动策略及证据级别，
都进入 manifest hash。未知字段、退休 profile、错配 operator/registry、改写已编译参数
均拒绝。base severity 相同**不代表有效剂量相同**，新机制必须使用新实验 lineage。

## 实现与现实边界

| Noise | 正式机制 | 保持的边界 |
|---|---|---|
| F1 | 8 秒相关时间的慢 RGB response drift，共享慢变量加有限通道差异 | 保留 onset/ramp；gain 相对偏移 ≤5%，offset ≤0.005；不是逐帧独立随机黑图 |
| F2 | 固定缺陷锚点；Clean/rest 接触响应代理量低通调节衰减深度、范围和形状 | 保留部分响应；无缺陷自由漂移；marker/support 不变 |
| F3 | 固定污染锚点；局部响应与可信图像平移驱动带状污染弯曲/宽度变化 | 冻结像素面积总量；不把接触质心移动直接解释为污染迁移；FREE/release 保持污染状态 |
| F5 | 当前帧接触形变，接触代理调节方向、形状与幅度 | 固定中心锚点；支持域内部、区域外 identity；保留 base peak，声明 80–100% 调制；最低边长 48，禁止折叠/边界裁剪补救 |
| F6 | 因果残留加载、历史 EMA、卸载恢复 | mix/buildup/recovery 系数固定，不叠加任意系数随机性 |
| A2 | 精确计划缺失总量的 burst/recovery 排列 | 高缺失率下可行 burst 上限在编译时明确；不是 Gilbert–Elliott 的实测样本 |
| T1 | 队列延迟积累、驻留、排空事件 | lag 0 到 base lag；每帧变化 ≤1，双侧共用 source map，无未来帧/倒序 |
| T2 | 多次冻结与恢复，每段独立绑定被保持的 source | 至少一帧恢复；冻结时长不超过明确编译上限；不伪造新 source time |
| T3 | 固定一侧相对偏差漂移，归零同步 | 参考侧即时，延迟侧有界且不切换身份；不变成共同延迟 |

A1 流缺失、F4 局部/诊断全帧无响应、F7 饱和、C1 身份错路由、C2 静态配准
保持原定义。F6 不是新随机噪声，而是完善既有因果状态和验证。

光学驱动只有故障注入前的 RGB/rest、source time、contact phase。它们是
**工程代理量，不是 force/shear/slip 真值**。可信运动不足时不更新运动状态，
不临时生成随机位移。F3 精确面积守恒不保证原 calibration 的接触响应覆盖率；
实际 overlap 单独记录。数值范围尚未用真实传感器数据标定。

## 时间、因果与缓存

光学状态由 source 时间推进，重复时间戳不推进状态；状态在新 episode 创建时 reset。
传输事件使用 dense delivery index，而不是 policy query 次数或 wall clock。
`schedule_horizon` 必须等于原计划 stop；提前结束只验证已执行前缀，
不得按实际长度重排 erasure/freeze，也不得延长 episode 凑暴露量。
全 source map 在编译和会话初始化时检查，缓存上界由最大实际 source age 推导。

## 输入证据和离线回放

`StreamingFaultSession.last_diagnostics` 返回只读快照。Online delivery 导出
`dynamic_evidence`，记录每帧 source 状态和光学实现参数，绑定 manifest、
Clean/delivered trace、逐行 record hash；它不进入模型 observation。
`noise_validation` 独立检查 delivery，另核对 sidecar 绑定。
绑定校验是完整性检查，不是密码学身份认证，也不证明物理真实性。
光学独立 reference 自行重建状态和像素变换，不调用生产状态推进函数。

离线预览可导出 Clean、delivered、差分、source provenance、逐帧动态参数及滑块：

```bash
PYTHONPATH=src .venv/bin/python -m robotactile.observation_preview \
  condition-result.json new-preview-directory --indices 0 1 5 10 20 40
```

打开新目录的 `index.html`；它直接内嵌小型 JSON、引用导出的本地图像，无需服务器。
这是固定索引采样，不是全视频。缺少真实 server tensor 时仍显示 unavailable；
`--n0-live-profile` 的图像只叫 deterministic reconstruction，不能称为 encoder 实测输入。

N0 部署端可显式绑定实际 tactile encoder module 和实际 forward 参数选择器；
只有真实执行的 forward 能产生 tensor witness。不得按共享 VAE 的调用顺序/shape 猜分支。
采集会有 CPU 同步/字节开销，必须限制 query prefix、call 和 tensor byte budget。
当前源码接口和 CPU toy 验证不代表已验证云端 N0 模型模块绑定。

## 开发验证

从源码树运行，避免旧的非 editable 安装包遮蔽新源码：

```bash
PYTHONPATH=src .venv/bin/python -m pytest -q tests
.venv/bin/ruff check src/robotactile tests
```

验收包括正式编译/hash round-trip、退休 profile 拒绝、历史静态 hash、
状态 reset/clock/因果/边界、F3 面积与可信驱动、F5 no-fold、F6 固定系数、
event 前缀/censor/cache、篡改拒绝和实际输入采集与回放。
测试结论只覆盖执行过的测试；task SR、真实硬件可信度、GPU 性能和服务器部署须另行报告。
