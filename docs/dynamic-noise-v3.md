# 14 noise：更明显的因果动态 v3

`robotactile_shared_noise_contract_v5` 显式编译 `mechanism_driven_v3`。
统一入口仍为 `materialize_noise_contract()`。本文先说明基础 v3，再说明显式 variants；
基础模板为 `examples/protocols/mechanism_driven_v3.json`。基础 v3 保留 F4/F7/C1/A1
的静态语义；这不适用于后续显式选定的动态 F4 variant。旧合同和历史工件不自动升级。

当前选定模板是
[`mechanism_driven_v3_f3_pronounced_f4_dynamic50_80_a2_60_index1.json`](../examples/protocols/mechanism_driven_v3_f3_pronounced_f4_dynamic50_80_a2_60_index1.json)，
结合 F3 pronounced、F4 动态面积与 A2 目标 60%，14 类统一固定 onset index 1。全部模板的定位见
[protocols 说明](../examples/protocols/README.md)；准备工具要求显式 `--contract`，
文件名和文档选择不改变 CLI 默认行为，也不构成启动授权。

当前模板保留 S5、F1 六帧 ramp，只将原 index-5 来源模板的 `start_index` 改为固定 `1`，
并使用独立的 `source_canonical_id`。零基第 0 帧不注入，故障窗口从第 1 帧开始；
Clean、接触门控和动态机制不变，不保证全部故障在第 1 帧可见或立即满强度。
已有显式 `[0,1]` 一次性 onset 抽样能力为兼容保留，但当前模板不使用随机 onset。
旧 index-5 模板和此前视频证据保持原样；新 onset 的派生时序及 manifest hash 独立生成，
不自动修改既有冻结批次或沿用旧视频作为 index-1 的输入证据。
本轮只修改本地代码、运行 CPU 测试和离线可视化，不部署、不启动正式模型。

## F3：识别连续慢运动，而不是放宽证据门

旧版逐帧位移取整到像素后做 roll 比较，慢运动容易落入零位移死区。
新版用双线性亚像素反向采样，明确排除画面外和不共同有效的像素；无边界环绕。

- 仍要求可信接触、足够有效 optical support；相似度下限 0.98、相对静止改善量
  0.0001、位移范围 `(0.0005,0.08]` 不变。
- 运动匹配比较原始 clean RGB 的逐通道光度归一化形状，在完全相同的有效像素上
  比较静止与亚像素平移解释，避免固定 rest 差分的重心随整体 gain/offset 漂移而
  误触发形变。测试同时覆盖浮点与 uint8 量化的宽偏心接触；这不是对任意传感器噪声、
  非线性曝光或饱和现象的完整分离保证。
- 优先验证相邻帧；必要时使用过去 0.1–0.25 秒的帧，最多保留 32 帧。
  当前帧必须有与候选位移同向、能够改善匹配的局部形状运动，不能借很久以前的方向
  让静止输入持续弯曲。相邻帧的 source-time 间隔超过 0.25 秒也不借用旧位移。
- 无有效 driver / 断触清空历史；重复 source time 不推进状态；时间倒退拒绝。
  使用 sensor source-time，不使用查询次数、wall clock、未来帧或任务结果。
- F3 加载时间常数 0.4→0.2 秒；不可信运动/停止后的释放仍为 0.4 秒。
  可信运动后的目标方向归一化，最大形变包络仍为短边 7.5%。
- 永久损伤 core 始终保留，只增加可逆附着边界。记录实际 mask 面积、新增面积、
  contact overlap、可信运动与匹配时间基线。边界离散排序可能保留少量像素，不能仅凭
  bend 接近零就称为每个 mask 像素完全恢复。

这仍是局部 RGB/rest 变化的工程代理，不是测得的剪切力、真实材料参数或硬件校准。
相似度支持的是光学形状变化解释，不排除所有未建模的成像混淆因素。
独立复核还发现一个有限边界：窄偏心接触停止的同一时刻开始新增 offset，uint8
量化可让首个停止帧暂时沿用运动证据；该例下一帧开始正常释放，之后不再持续弯曲。
已加入有界回归测试，不能宣称停止与光照耦合时完全零误判。

## 基础 v3 与显式 variants

### 后续 F3 强化：pronounced_boundary_v1

针对“形变仍不明显”的反馈，新增显式 F3-only variant：
`f3_intensity_variant="pronounced_boundary_v1"`，仅允许与
`F3_persistent_surface_artifact + mechanism_driven_v3` 组合。
入口为 `examples/protocols/mechanism_driven_v3_f3_pronounced.json`；
原 v3 模板及冻结 manifest 不修改，其他 13 条件生成的 manifest hash 不变。

- 最大附着弯曲位移由短边 7.5% 提升到 18%，状态和最终 mask renderer 使用同一包络；
  两个空间模态的合成 L1 位移仍受限，不是单纯扩大显示比例。
- 加载时间常数由 0.20s 到 0.12s，停止后释放由 0.40s 到 0.60s，
  更快响应可信运动并保留短暂拖曳记忆；没有可信运动时仍释放，不自行随机摆动。
- 保持原固定 core、RGB 故障值、onset、calibration 和全部 motion gates。
  动态仅增加核心外附着边界；高覆盖的固定 core 会遮住部分形变，因此须检查实际新增
  mask 面积、帧间变化和模型输入像素，不能拿 state 幅度代替可见变化。
- 18% 是显式增强的工程光学代理，不是实测弹性参数或“物理认证”；
  有效遮挡剂量可能增加，不是等剂量实验，也不保证模型 SR 下降。
- 沿用 v3 对量化/光照混淆的已知边界，不宣称任意传感器条件下零误判。
  旧版和强化版均须独立 delivery validation，历史工件只读。

### 动态 F4 + A2 60%：保留的 index-5 来源模板

当前 index-1 模板沿用本节的机制参数。本节记录 index-5 来源模板：保留上述 F3
pronounced 的 0.18／0.12s／0.60s 参数，并显式修改两类条件：

- F4 registry 为 `mechanism_driven_f4_area_50_80_v1`，profile 为
  `intermittent_boundary_50_80_v1`。固定 50% core 始终失响应，外侧最多 30%
  间歇加入；总面积按 source time 在 50–80% 包络内变化。
  `dose=0.8` 是最大面积包络，不能解释为恒定值或平均失响应率。
  过渡使用 cubic smoothstep，seed 决定 1.0–1.6s 过渡和 0.15–0.35s 端点驻留。
- A2 `dose=0.6` 是完整计划窗口的目标 erasure；沿用 v3 burst/recovery 机制和
  exact erased count 的离散计划规则。提前结束只执行前缀，不保证该前缀恰为 60%。

该来源模板保留 S5、`start_index=5`、F1 六帧 ramp 及其余模板语义。中间模板
`mechanism_driven_v3_f3_pronounced_f4_70_a2_60.json` 的 F4 是固定 70%，
不得与当前动态 50–80% 模板混称。新模板编译产生独立 manifest；
这些参数是工程假设，不是硬件校准，也没有由此建立 task SR 结论。

### 基础 v3 对照

下表描述基础 v3；当前选定模板在 F3、F4、A2 上采用上文显式 variants。
表中“静态不变”和下文“四静态 hash 不变”均指基础 v3 对照的回归边界。

| Noise | 基础 v3 实现 / 保留项 |
|---|---|
| F1 | seeded 高低驻留交替，取原 gain 区间两端各 20%；共模 0.6–1、通道 0.7–1、offset/ramp、驻留 0.5–2s、转场 0.1–0.4s 边界均不变。增强状态对比而非继续压黑 |
| F2 | 原失敏 support 内权重逐点保留；外围附加面积上限 25%→40%，仍由负载代理加载/卸载，不自由漂移 |
| F3 | 上述亚像素/有界时间证据与 0.2s attack；最大包络、核心、置信门不变 |
| F4 | 固定失响应区域 / 原全帧黑图，静态不变 |
| F5 | 成熟接触峰值从 `base*(1+0.1*load)` 到 `base*(1+0.15*load)`；采用新版运动验证驱动方向，保持接触门、内部支持域和 no-fold 校验 |
| F6 | 65% 原恢复分支 +35% 20s 慢分支、mix=.97，全部数值保持 v2；用较长合成释放段展示时间过程，不靠延长故障时间制造动态 |
| F7 | 固定饱和 knee/曲线，静态参数不变 |
| T1 | 同 seed 保留 v2 queue events/source map；baseline+0–2s 增量不再放大 |
| T2 | 在原 nominal–2×nominal 包络内交替短段 `[1,1.2]×nominal` 与长段 `[1.8,2]×nominal`，帧数取整；seed 决定起始类别。恢复仍为 4–12 个真实新帧，尾段照实 censor |
| T3 | 同 seed 保留 v2 相对时序队列；参考侧即时，延迟侧身份固定 |
| C1 | 固定传感器身份互换，静态不变 |
| C2 | 垂向 slip 8–20→12–24px、转角 1–3→2–4°；原平移和过渡/驻留时间不变，同 seed 维持时段与符号；缺失边缘仍 rest fill，无 wrap |
| A1 | 持续 stream absence，kernel 保持 null；模型边界零填充另行标明 |
| A2 | 保持完整计划窗口 exact erased count；恢复集中为连续 2–3 帧，因而恢复次数减少。短窗口不足时明确采用可分配的剩余帧，不凑帧、不按提前结束重采样 |

F2/F5/C2 的有效剂量会增加，不能称为等剂量对照；F1/T2/A2 的时间分布改变也可能
改变模型有效暴露。新版必须使用新 manifest，不覆盖旧 accepted 工件，也不跨 attempt 拼接。
更可见的变化不保证模型 SR 更低；需要另行授权的闭环实验才能评价任务影响。

## 验证和视频

测试覆盖新合同 14 条件 round-trip/独立 delivery validation、旧 profile 回归、四静态
hash 不变、F3 慢亚像素运动、静止/亮度变化/噪声、float/uint8 光度反例及慢移正例、
反向/释放、边界与 source gap，
以及 F5 no-fold、C2 刚体边缘、T2 尾段和 A2 exact count。

```bash
PYTHONPATH=src .venv/bin/python -m pytest -q tests
.venv/bin/ruff check src/robotactile tests
```

视频单列 recorded-flow 与 synthetic driver。真实录制流 293 帧/60Hz 全部保留；旧版
与新版 F3 使用同一输入、rest、calibration 和原包络比较。长时间 synthetic 数据仅用于
展示时序/残影算法，不能当作延长后的真实录制或正式 episode。

N0 image 是 `prepare_n0_image` 条件重建，不是 encoder capture；kernel mask 的彩色
标注不送入模型。视频为有损显示文件，验收依据原数组 hash 和逐帧 diagnostics。
