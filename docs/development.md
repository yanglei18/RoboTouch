# Extending RobTouch

Use the [public Python API](../src/robotactile/api.py) from a pinned checkout.
The examples below use the existing `robotactile` namespace. The API is
experimental and can change between 0.x releases.

## Add a policy in your own Python process

Start with the schema for a built-in adapter. This describes the expected
configuration without constructing the model.

```python
from robotactile.api import native_config_schema

print(native_config_schema("act"))
```

1. Implement [ClosedLoopPolicy](../src/robotactile/model_support/closed_loop/interfaces.py).
   Keep model identity explicit. Separate inference from committing executed
   actions. Reset policy state at each condition and release owned resources
   on close. The shared kernel owns the perturbations.
2. Describe the constructor, injected runtime and validated parameters in a
   [NativeAdapterSpec](../src/robotactile/adapter_config.py). Pass the same
   adapter mapping to schema discovery and policy creation.
3. Keep the model checkpoint, stats, action semantics and sampling cadence
   attached to the new experiment identity. Use a separate output directory.

```python
from robotactile.api import AdapterConfig, NativeAdapterSpec, native_registry

def build_policy(spec: NativeAdapterSpec, runtime, cfg: AdapterConfig):
    # The caller supplies a trusted constructor and a configuration for "my_policy".
    catalog = {"my_policy": spec}
    registry = native_registry({"my_policy": runtime}, adapters=catalog)
    return registry.create(cfg)
```

An explicit catalog replaces the built-in catalog for that registry instance.
Registrations are local to the Python process. A separate batch-service CLI
process needs its own deployed adapter and factory bindings. See the
[deployment guide](reproducible-deployment.md) before preparing a batch.
Neither the snippet nor the offline preview starts a closed-loop evaluation.

## 二次开发入口

从 [贡献指南](../CONTRIBUTING.md) 和 [复现部署](reproducible-deployment.md) 开始。
`robotactile.api` 是 developer-alpha 的统一导入面；0.x API 尚未承诺稳定 SDK。
先在独立 checkout 和外部输出目录开发，既有批次保持其冻结源码与工件。

公开导入面与实验合同需要分别管理：`robotactile.api` 便于定位当前类型，但不承诺
跨 0.x 版本兼容；复现方仍需固定源码 SHA。`kernel`、`model_support` 和控制层模块
属于实现入口，直接依赖它们时应记录所依赖的版本。已冻结的 schema、factory path、
manifest/hash 和结果选择规则则是对应批次的合同，不能随内部重构一起替换。

| 扩展目标 | 现有入口与约束 |
|---|---|
| 接入 policy | `robotactile.api.ClosedLoopPolicy`、`PolicyIdentity`、`ActionPlan`；模型配置入口为 `native_config_schema`、`decode_native_config`、`native_registry` |
| 接入任务／模拟器 | `SimulationBackend`、`ResetReceipt`、`ExecutionBatch` 与 `EvaluationRecord`；明确 reset、action 和 success 语义，不在适配层悄悄改变任务判据 |
| 组织 episode | `EpisodeSpec`、`EpisodeLimits`、`run_episode` 与 `ResourceScope`；沿用资源所有权和清理边界 |
| 接入触觉输入 | `OpticalSensor`、`optical_record`、`FaultSession`；真实模型输入证据使用 `TorchInputCapture` 或现有 input-evidence transport |
| 新 fault／协议 | `src/robotactile/kernel/` 与 `noise_contract.py`；沿用统一 compiler 和 manifest，禁止在模型 adapter 复制 fault 算法 |
| 新原生集成 | `src/robotactile/integrations/`、`model_support/`；外部源码与权重单独配置，factory path 与源码 pin 明确记录 |
| 结果与监控 | `scoring.py`、`batch_records.py`、`dashboard/`；只读消费原工件，不以展示逻辑重写 accepted 或重试状态 |
| 控制与 publication | `controller.py` 内的历史逐 lane／publication 主流程、`coordinator.py` 的逐 RPC 接口；基线与必要兼容见 `control-baseline-63f.md` |

Policy 的最小实现包括 `identity` 与 `reset(context)`、`infer(observation)`、
`commit(execution)`、`abort(reason_code)`、`close()`。`infer` 接收模型可见的
`ObservationRecord` 并返回 `ActionPlan`；`commit` 接收实际交付的 `PolicyExecution`，
不能把提出的 action 数量当作已执行数量。checkpoint/config hash、action spec 和
触觉能力写入 `PolicyIdentity`，fault 处理继续由共享 episode 路径负责。

需要声明原生参数时，在 adapter 中提供 `NativeAdapterSpec` 和 `ConfigField`，
通过 `native_config_schema(name)` 查看该模型的字段；原生 `AdapterConfig.options`
只接受 `identity`、`parameters` 两个对象。`decode_native_config` 不向原 JSON
补默认值或改写 hash，省略的可选字段交给 constructor 的既有默认值。运行资源通过
`native_registry(resources, adapters=...)` 注入；显式 `adapters` 会替换内置目录，
不是自动合并。constructor 只组装 adapter，客户端在 reset/infer 阶段启动。
无需此配置封装的 factory 可直接使用 `Registry.register(name)`；代码由调用方注册，
不从 JSON 自动导入第三方模块。

Backend 必须声明 `backend_id`、`action_spec`、`success_predicate_id`，并实现
`reset(context) -> ResetReceipt`、`observe() -> EvaluationRecord`、
`execute(actions) -> ExecutionBatch` 与 `close()`。`observe` 返回 evaluator 可见的
clean record；`execute` 返回真实 clean transitions。明确拒绝的 action 不生成观察，
也不消耗已执行 action；无法确定实际执行情况时应报告边界／基础设施错误，不能伪造
成功 transition。拒绝是否影响 episode 合格性由冻结策略决定。

新增 fault 先区分同一输入域的新 operator 与新的输入域／validator 合同：前者接入
共享 compiler、manifest 和 `FaultSession`；后者才需要进入 kernel 扩展对应合同。
触觉布局、rest reference、时序和 calibration 都应显式绑定到新版本，不能在 policy
或 backend 的预处理里隐式实现第二份扰动。资源获取沿用 `ResourceScope`，借用的
服务与本次创建的资源分清所有权，避免关闭其他 episode 或 worker 正在使用的服务。

控制层开发先看 [生命周期与恢复入口](control-lifecycle.md) 和
[63f 基线恢复边界](control-baseline-63f.md)。controller 与 QueueLedger 使用同一版
逐 RPC/Future 合同，不混用后续批量调用或拆分 helper。新增展示逻辑不应承担调度
或批准重试的职责；缺少调用确认不等于允许新建 attempt。

新 backend 应实现现有接口的真实方法与数据合同，而不是仅返回“成功”的 wrapper。
`integrations/univtac.py` 展示资源获取与被动证据 capture；历史对象转换位于可选
`compat` 边界，新集成不需要导入旧仓库。`examples/deployment/legacy_*.py` 名称可能
已进入冻结 factory path，不能因命名过时而直接改名或删除。

新增任务、模型、fault 或输入域时，在独立的版本化 contract 中明确语义，并取得对应
实验授权后再准备新 batch。调整编译器、validator、schema、registry 或 factory path
可能改变工件身份；要说明对原 pin 的影响，保持原批次可读取。纯调度变化也应保留原
科学配置并记录新的 execution lineage，不能原地改历史 manifest。

验证范围应与实际工作对应：CPU synthetic、原生依赖检查、encoder 输入 capture、
closed-loop、正式 cohort 结果分别报告。开发检查命令见贡献指南；本文整理按用户要求
未新增或运行测试、构建、审计，也未部署或启动任何服务。后续获得验证授权后，应把
验证证据绑定到实际源码 SHA 与环境，不能将历史日志当作当前实现通过的证明。

### 触觉采样的缓冲所有权

恢复后的实现不启用此前的 `hooks/sensor_sampling.py`，不能将旧诊断 hook 当作当前入口。
历史 depth 显示缓冲别名行为仍保留，详见 [恢复边界](control-baseline-63f.md)。以下是
后续独立开发的接口约束，不代表本轮已修复该行为：相机原始 depth 保持米制；毫米
height map、uint8 显示图使用独立存储，不能通过 `view` / `reshape` 后的原地运算
覆盖原始相机缓冲。改变公式、刷新周期、clipping 或光学标定需要对应实验语义授权。

诊断 RGB/depth 一致性应记录同次采样的 sensor/camera frame、timestamp、原始 depth
范围、optical indentation 及输出 hash。连续相同 RGB 不能单独证明数据过期；depth
推导的 contact phase 也不能代替光学模型的真实接触响应。若涉及接触阈值或标定
不一致，必须单独申请语义变更，不能通过增强图像或降低验收门槛补齐 witness。
已有冻结 worker 不会因本地源码提交而热更新；独立诊断不产生正式 accepted 结果。

`contact phase` 与 optical contact 是两种证据，不可互换：phase 使用 observation
映射中的 far-plane / hysteresis，而 TacEx optical indentation 使用自身相机到 gel
表面的标定距离。物体进入 phase 的距离区间但尚未压入 optical surface 时，depth
可以持续变化、phase 可以进入 contact，而 marker-less RGB 仍是无接触背景；此时
应展示“缺少光学响应前提”，不能把相同 RGB 自动判成采集超时，也不能把 marker
动画当成模型收到光学接触信号。当前 N0 EE8 使用 `rgb`，不是 `rgb_marker`。
回放诊断同时消费 `transition.clean_record` 中真正交付的 payload；不为记录数据
额外调用 observation / render，以免改变采样时序。

### ACT 的显式120Hz派生

当前实现入口为 `kernel/sampling.py`，版本标记为 `physical_60_to_120hz_v1`。
在新 manifest 的编译输入中显式提供 `sampling_transform` 和 `sample_period_s=1/120`；
编译器从原60Hz输入重建相同 seed 的事件抽样，再换算采样网格。此接口只接受
`start_index=1` 和偶数长度的新窗口，不修改未带该标记的60Hz路径。

时间类帧数和周期换算保持原物理时长，剂量、占比与物理时间常数保持原意；
T1/T3 的因果 source map 重新生成，不能对所有参数盲目乘二。该模块不选择模型、
不扩大任务预算、不生成重试授权，也不迁移已有 frozen manifest。
原生 request 与 `EpisodeLimits` 的一致性说明见 [复现部署](reproducible-deployment.md)。
