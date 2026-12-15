# 机制驱动 noise：详细代码开发计划

> 本文件为历史 v1 计划。下文状态、文件清单与命令反映原交付时点；当前选定模板及
> 机制边界见 [dynamic-noise-v3.md](dynamic-noise-v3.md)，开发入口见 [README](../README.md)。

状态：**已按用户“原地完整修改、正式代码模式”实施**。当前接口与验收边界以 [正式实现说明](dynamic-noise.md) 为准；本文件保留开发分解，不构成部署授权。
范围：RoboTactile-next；修改 F1/F2/F3/F5/A2/T1/T2/T3，完善 F6；其余五类保持原定义。
不修改现有冻结实验的 manifest、onset、severity、registry、seeds、checkpoint、运行代码或结果。

## 1. 目标与现有基础

目标不是让每一帧都不同，而是使响应漂移、污染形变、历史残留和传输事件具有明确机制。
所有新增方案先标记为工程假设；没有硬件标定数据时，不宣称实测分布、真实力或滑移。

可直接复用：

- `noise_contract.materialize_noise_contract()`：共享配置到各条件 manifest 的入口。
- `operator_parameters.materialize_operator_parameters()`：严格字段检查、实例参数与 hash。
- `OpticalDelivery`：每 episode 的光学状态、rest reference、marker/support 和实际 source dt。
- `StreamingFaultSession`：dense observation 上推进故障，保留有界历史输入。
- `streaming/temporal.py`：按 source map 交付；已有 T1 动态 lag 与缓存年龄计算。
- `validate_delivery()`、`measure_optical()`、`validate_operator_semantics()`：现有独立验收入口。
- observation archive、query-bound input evidence、TorchInputCapture、preview exporter：输入证据与回放。

重要限制：

1. 旧候选 `bounded_correlated_v1` 已移除；正式代码只有 `mechanism_driven_v1`，不维护动态回退分支。
2. 当前 shared contract v2 硬性检查 F1 的固定目标与 T2 的单次 hold duration，不能绕开检查硬塞新逻辑。
3. optical delivery 有 Clean RGB、rest、source time、contact phase，没有已声明的真实 force/shear/slip。
4. 当前 F6 已有逐像素历史 EMA、加载/恢复时间常数、pre-window warm-up 与支持区域处理，不从零重写。
5. N0 现有 server capture 是 transformer conditioning latents；preview 的 model_input 可能只是离线重建。

## 2. 版本和参数合同（先实现的共同基础）

### 2.1 正式代码与历史证据边界

- 删除旧动态候选实现。静态 operator 保留给未调整的五类及历史工件；不偷偷升级被冻结的 v2 合同。
- 原公共入口编译 shared contract v3：`robotactile_shared_noise_contract_v3`。
- 新合同固定为九类选择唯一 `mechanism_driven_v1`，保留现有 operator ID，不增加可回退的 profile 开关。
- 下文各 noise 小节的名称是机制说明，不是多个可配置 profile；全部使用唯一正式 profile。
- 新合同继续绑定 base registry/dose、onset、rest/calibration hash；另行记录 dynamic bounds。
- base severity 相同不代表平均有效剂量相同；新 profile 必须独立比较，不能并入旧结果。
- 新旧解析分别严格验证。未知 profile、错配 operator/registry、非有限参数、缺失必需参考均拒绝。
- 现有 `[0, 1]` onset 一次抽样规则与 seed 命名空间保持不变，不让动态过程再次抽 onset。

### 2.2 冻结内容

每个新 profile 冻结：版本、参数表/校准摘要、驱动定义、时间基准、seed namespace、上下界、
状态初始化/reset、sensor-slot 相关性、缺失证据策略、数值/边界策略、支持的输入域及最低尺寸。
不可任由调用方传入未经登记的任意参数；有真实标定数据时，显式绑定其版本和 SHA256。

区分两种轨迹：

- **外生轨迹**：A2/T1/T2/T3 的全计划 schedule 可在运行前冻结；F1 的趋势/扰动规则按 seed 冻结。
- **接触驱动轨迹**：F2/F3/F5/F6 的算法、限幅和初始化冻结，但真实状态取决于当前/历史输入；
  运行时记录 realization trace，不能把它伪装成运行前就知道的固定序列。

光学时间采用实际 source dt；传输 schedule 使用已声明 observation cadence，不能按 policy query 次数计时。
同 profile、seed、输入序列、数值环境应可复现。不同输入历史导致不同形变，不算不确定性缺陷。

## 3. 光学侧开发包

### 3.1 F1：`response_drift_v1`

- 保留已声明 onset/ramp；在新合同定义的响应包络内增加慢趋势和相关扰动。
- 使用共享慢变量加有限通道差异驱动 RGB gain/offset，不对三个通道逐帧独立随机采样。
- 登记 gain/offset 上下界、漂移速率、相关时间和通道耦合；不为制造变化而扩大到黑图消融。
- 输出每帧 gain/offset、饱和像素比例及相对 Clean 的响应偏差。
- 验收：空间一致、时间变化有界、RGB 合法、无 onset 前修改；固定 seed 的轨迹可复现。

### 3.2 F2：`anchored_sensitivity_v1`

- 固定缺陷锚点，扩展局部衰减场的深度、支持范围和椭圆形状；不让缺陷自由游走。
- 首版用接触图像代理量经低通状态调节响应，在稳定输入下趋稳，不叠加无根据的随机运动。
- 基础参数为 retained gain、core/support radius；新增耦合幅度、变化速率、状态时间常数。
- 新 profile 明确要求保留部分响应；base dose 与该要求冲突的组合编译失败，不静默抬高 gain。
- 验收：区域外不变、marker/support 合同保持、衰减单调且有界、不生成完全坏区。

### 3.3 F3：`contact_contamination_v1`（核心改造）

- 正式 F3 明确对应可变形污染；历史静态工件不被重新解释或改写。
- 新增每 slot 的污染状态：初始 mask/局部形状系数、当前形变、前次时间、可信驱动摘要。
- 驱动仅取故障注入前、同一 rollout 的当前/历史 Clean RGB 与 rest residual，以及 contact phase。
  这里的 Clean 是同一时刻注入前输入，不是另一条反事实 Clean rollout。
- 提取接触响应覆盖、局部响应变化和可信局部图像运动；这些均标为 proxy，不当作 metric force/slip。
- 接触重叠区产生有界压展/弯曲；有可信运动时有限拖曳。禁止按接触质心直接重定位整个污染区域。
- 无接触时污染持续存在且不继续迁移；稳定接触后收敛；解除接触不自动清空污染。
- 支持不足时不造出运动：保留状态并记录 driver unavailable；若基准协议要求该证据，则拒绝资格。
- 初版不实现分裂、生成、消失或完整流体模拟。空间规则、marker 处理和面积预算都显式冻结。
- 记录 mask 面积、接触重叠率、质心/边界变化、驱动置信度与速度；不通过自动调形维持旧 85% 覆盖。
- 验收：静止不漂、局部运动才拖曳、污染连续、像素域合法、无未来信息、无跨 episode 残留。

### 3.4 F5：`contact_distortion_v1`

- 复用已有 compact-support warp 和边界/no-fold 约束，但新增接触驱动的方向/强度/局部形状状态。
- 缺陷锚点固定，只有与接触重叠的区域被调制，不让支持域追逐目标。
- 固定最小/最大形变量与平滑时间；无可靠运动时不伪造旋转或方向变化。
- 沿用同帧采样，保持支持域外 identity；不改变全局坐标配准（避免混成 C2）。
- 以整个允许参数包络验证内部支持、最大形变与 no-fold，不依赖运行中裁剪或减小剂量救场。
- 若保留现有最低边长 48 的约束，应在新 profile 明示；小图和不兼容大支持组合编译/输入校验拒绝。

### 3.5 F6：完善已有空间记忆

- 先为加载、保持、卸载、再次接触建立明确行为测试，复用现有 EMA 和两个固定时间常数。
- 重点处理重复时间戳、真实 dt、marker 遮挡的支持来源、pre-window warm-up 和 episode reset。
- 记录 memory norm、加载/恢复状态及残影衰减，不让 mix/tau 随时间随机摆动。
- 若现有逻辑已满足这些行为，仅增加验证与证据；不为凑数量改变数值公式。
- F6 在现有主路径完善因果支持与证据，mix/tau 保持固定，不引入随机系数分支。

## 4. 传输时序开发包

共同规则：在预定 horizon 上冻结 schedule，episode 提前结束只截取已执行前缀；
不能用实际结束长度重新分配故障，不能延长 episode 来凑暴露率。每次观测推进一次，chunk 内
不调用模型的观测也推进；`infer_delivered()` 不能再次推进同一状态。

### 4.1 A2：`burst_erasure_v1`

- 新增正常/拥塞事件生成器，输出现有 `erased_offsets`，继续复用 availability delivery。
- 登记 planned horizon、缺失总量、burst 长度、恢复间隔、seed 和 sensor 相关策略。
- 首版采用固定 planned erasure budget 的受约束 burst 排列，不将其宣传为无条件 Gilbert–Elliott 样本。
- 固定缺失总量与最短恢复/最长 burst 无法同时满足时拒绝配置，不静默改剂量或放宽限制。
- 复用 `episode_censored_v1`，报告实际暴露和 right censoring；无故障被观察到时不称注入已验证。

### 4.2 T1：`queue_delay_v1`

- 复用已有 `lag_frames_schedule`、paired-slot `source_index_map` 与 hold-first。
- 新增有限排队积累/消退事件，并可包含有界相关 jitter；明确这是固定延迟的独立变体。
- 限制最大 lag、变化率、source 单调和 causality；离散到帧时先验证整条 schedule。
- 旧随机延迟候选已删除；缓存上界由正式事件 source map 计算。

### 4.3 T2：`burst_freeze_v1`

- 新增多个半开区间 `freeze_intervals`，每段绑定最近有效 `held_source_index`。
- 冻结期间 payload/source 不前进，恢复时使用当前帧；onset=0 按明确 hold-first 初始化。
- 输出完整 `source_index_map` 和 `maximum_hold_frames`；不再用单一 hold duration 验证多段冻结。
- 更新 temporal delivery 的固定冻结结束 bypass，以及独立 held-last validator 的版本分支。

### 4.4 T3：`clock_skew_v1`

- 固定参考侧和 delayed slot；新增有界 `skew_frames_schedule` 与逐 slot source map。
- 实现缓慢漂移及受控重同步；不交换延迟侧、不伪造未来时间戳、不把共同延迟当作 skew。
- 用真实 source time 同时报告两侧 source age 和相对差；frame lag 不直接伪装成实测毫秒。
- 每 slot 保持 source 非递减；同步恢复可以向当前帧前进，不能倒退。

## 5. 文件与责任分界

下表模块默认相对 `src/robotactile/`；显式以 `src/` 或 `examples/` 开头的路径相对仓库根。
下表为设计分解；实际新增 ContactDynamics、event_schedules、preview_html 与证据测试已进入源码，精确接口见正式实现说明。

| 文件/模块 | 开发内容 |
|---|---|
| `src/robotactile/noise_contract.py` | v2/v3 严格分发；逐条件 profile；新 F1/T2 合同；summary 暴露版本和驱动类型 |
| `kernel/operator_parameters.py` | 唯一正式 profile 编译、descriptor hash、strict bounds；历史静态解析不升级 |
| `kernel/manifests.py` | 区分配置重编译和运行证据裁剪；保留 planned horizon 与前缀 |
| `kernel/mechanism_profiles.py`（新增） | 小型 profile 校验/编译分发，冻结纯配置；不另建通用插件框架 |
| `kernel/optical/contact_dynamics.py`（新增） | 因果图像代理量、F2/F3/F5 每 slot 状态与有界几何更新 |
| `kernel/optical/delivery.py` | 接入 profile 分支，向新状态更新传入 phase/source dt/可信 field，不污染旧路径 |
| `kernel/optical/parameters.py` | 注册光学新 bounds、输入支持和不兼容组合 |
| `kernel/optical/dynamics.py` | 替换旧候选，正式机制参数/几何；不留动态回退实现 |
| `kernel/streaming/event_schedules.py`（新增） | A2/T1/T2/T3 确定性事件编译和完整 map 校验 |
| `kernel/streaming/session.py`、`temporal.py` | 新 map 的消费、dense cadence、缓存上界；不另起调度服务 |
| `kernel/optical/validation.py`、`operator_validators.py` | 独立参考与 profile 语义检查；不能仅信 injector 自报 trace |
| `kernel/closed_loop/validation.py`、`noise_validation.py` | 动态暴露/censoring、证据 hash 与 profile 验收分发 |
| `engine.py`、`observation_archive.py` | 版本化动态 sidecar 的绑定与验证，不改写旧 archive |
| `observation_preview.py`、`examples/deployment/export_input_previews.py` | 时间序列、参数曲线、证据等级；复用现有导出入口 |
| `model_support/transport/n0_input_evidence.py` | 显式适配真正 tactile encoder 输入；保留 transformer latent capture |

`static_parameter_view()` 仅排除派生 schedule；profile、驱动、剂量/事件界限不能被排除而误判同协议。
`rematerialization_inputs()` 必须保留新 profile 及 planned horizon。不得把 runtime 结束裁剪实现为重新抽样。

## 6. 验证与测试矩阵

新增测试文件按职责分离，保留 `tests/test_dynamic_noise.py` 和旧 golden fixtures：

- `tests/test_mechanism_profiles.py`：严格字段、schema/profile 配对、hash、序列化、重建、非法参数。
- `tests/test_contact_dynamics.py`：F1/F2/F3/F5/F6 的具体行为、几何边界、dt、support 和 reset。
- `tests/test_temporal_events.py`：A2/T1/T2/T3 schedule、censoring、因果、缓存、chunk cadence。
- `tests/test_dynamic_evidence.py`：trace/归档/RPC/preview 绑定及篡改拒绝、实际 forward capture。

必须覆盖：

1. **历史边界**：静态 manifest/交付/provenance golden 不变；旧候选动态 profile 明确拒绝，不做 fallback。
2. **前缀不变性**：同一计划下，提前结束的共同前缀相同；追加未来帧不影响过去状态。
3. **时间**：dt=0、非均匀 dt、逆序/非有限时间；光学按 dt，时序按已验证 cadence。
4. **随机性**：无 global RNG；seed namespace 分离；左右相关性符合声明；reset 后可重放。
5. **接触**：FREE/ONSET/SUSTAINED/RELEASE，固定输入收敛，低置信度/marker 覆盖不造运动。
6. **空间**：最小图、非方图、全边界、最大支持/剂量、全允许变形包络；域外像素不变。
7. **传输**：onset 0/1、burst 中止、恢复首帧、最大 lag、source 不回退、无未来帧、不丢错误源缓存。
8. **独立校验**：修改 payload/mask/schedule/driver/hash 任一项均应被对应检查发现。
9. **负对照**：未选择 profile 的条件完全不变；A1/F4/F7/C1/C2 不意外接入新动态分支。

参考验证器从输入历史重建驱动与变换；可以共享 schema/常量，不能直接调用生产状态更新/warp 后比较自身。
跨平台浮点像素差异须规定固定 dtype、舍入与容差；严格几何/因果/hash 约束不通过放宽容差绕过。

## 7. 输入证据与可视化验收

每个新 attempt 的动态 trace 绑定 campaign/group/attempt、operator/profile、manifest SHA、slot、
delivery/source index/time、驱动置信度、实现参数和状态摘要；终结时保存 trace 完整性 hash。
运行中是 append-only 前缀，不把未终结 trace 标为完整验收。

复用现有 observation archive，新增版本化 sidecar；不默认给旧 manifest/trace 添加字段。
每帧只存必要标量/摘要；完整 mask/图像按预先声明的采样规则导出，不能持续复制全量大 tensor 耗尽磁盘。
这些审计字段只在 sidecar，不能泄漏到 blind policy observation。

展示必须区分：

1. **delivered RGB**：真实交付及归档绑定。
2. **preprocessed tensor**：只有实际 encoder 前捕获才这样标；离线重建只能标 reconstruction。
3. **selected forward arguments**：N0 当前已有 transformer latents；不是 RGB，也不能反推完整预处理。
4. **causal use / task success**：上述证据不证明模型因果依赖，也不等同任务成功率。

在真实 tactile encoder 边界接入捕获前，先确认具体函数和左右 tactile 分支身份；不能按调用顺序猜 shared VAE。
复用 `TorchInputCapture`、query scope 和跨进程 receipt；没有捕获就显示 unavailable，不以重建图补位。

回放内容：同一时间轴的注入前 RGB、fault mask/状态、delivered RGB、可用的真实 tensor/latent摘要，
加参数/面积/接触覆盖/source age 曲线。健康、失败、未完成工件均可只读查看，状态单列；
不只挑最低 accepted seed 展示，也不将失败 attempt 导入 accepted。
现有 dashboard 没有新 schema 的已验证接入；最小先完成 exporter 与独立回放，再接当前只读界面，
不重启实验服务。需要服务生命周期变更时另列部署步骤。

## 8. 开发里程碑与完成门

| 阶段 | 可交付内容 | 完成门 |
|---|---|---|
| P0 基线 | 相关源码/配置摘要、静态历史 golden、现有证据入口定位 | 只记录目标文件，不备份/清理整仓或触碰实验 |
| P1 合同 | v3、profile 参数编译、planned horizon、版本/参考绑定 | 严格编译与 roundtrip 测试；旧 hash 不变 |
| P2 光学 | F1/F2/F3/F5 增量实现，F6 行为完善 | 接触/时间/几何独立验证通过 |
| P3 时序 | A2/T1/T2/T3 schedule 和 streaming 消费 | 完整 map、censoring、cache、chunk 测试通过 |
| P4 证据/UI | 动态 sidecar、实际 tensor 适配、回放和只读展示 | 证据等级准确、hash/query 绑定通过、无伪实测 |
| P5 本地验收 | 全套测试、Ruff、必要的 Python 3.10/非 editable 包检查、设计文档 | 无旧路径回归；未执行的 native/GPU 检查显式列出 |
| P6 独立实验 | 新配置/参考与 source hash 冻结，小型实际输入链验收，再正式批量 | 另需冻结配置确认与启动授权；不复用旧批次结果 |

每个开发包先完成 coherent 实现，再统一跑针对性验证；失败后只修具体问题。
P1 后光学与时序可并行，分别拥有模块与测试；共用合同/参数入口由主开发者统一集成，避免重叠改动。
P4 的 archive/exporter 可早期搭建，但真实输入链验收依赖 P2/P3 完成。

本地验收命令（结果应以最终交付记录为准）：

```bash
PYTHONPATH=src .venv/bin/python -m pytest -q tests/test_mechanism_profiles.py tests/test_contact_dynamics.py tests/test_temporal_events.py tests/test_dynamic_evidence.py tests/test_dynamic_noise.py tests/test_random_onset.py
PYTHONPATH=src .venv/bin/python -m pytest -q tests
.venv/bin/ruff check <本次修改的源码与测试文件>
.venv/bin/ruff format --check <本次修改的源码与测试文件>
```

仓库现有 venv 可能加载非 editable 旧包，源码验证必须显式 `PYTHONPATH=src`。
包验证使用隔离环境，不在实验使用的环境中执行升级或重新安装；临时产物设置容量预算并保留报告。

## 9. 参数选择与边界

代码结构/模式按本计划执行；数值幅度、时常数、事件分布、F3 初始污染/参考属于科学配置，
不能从旧 S5 名称推断，也不能根据正式 test SR 调整。实现时先提供有明确工程标记的离线 fixture，
正式 preset 则来自独立参考/标定，或用户明确批准的工程范围，并记录证据级别。
支持不足、不兼容剂量或缺少真实输入证据是明示的阻塞项，不用 fallback 修改科学含义。

完成开发只表示代码与本地证据闭环合格；不表示已部署、24GPU 启动、rollout 完成或现实真实性已验证。
本计划不授权修改既有 `n0-twam-random01-all8-test10-20261010-v1` 或任何其他冻结批次；本轮未检查其运行状态。
