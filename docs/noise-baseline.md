# 统一扰动基准

2026-11-06 用户指定：今后所有模型的正式鲁棒性评测，沿用附件视频对应的
`mechanism_driven_s5_index1_v5_raw_response_v2`、S5，以及既有 N0-TWAM / ACT
冻结扰动。基准标识为 `univtac-v5-response-v2-s5-index1`。

## 权威来源

- 合同：[mechanism_driven_v5_response_v2.json](../examples/protocols/mechanism_driven_v5_response_v2.json)。
  文件 SHA256：`e2b0346fff4a8f1b5b49d164438ed18e9e3308df39356ed209dac0d57a11ec2c`。
- 60Hz：`n0-twam-v5-response-v2-index1-all8-test100-20261013-v1` 的 task protocols。
- 120Hz：`act-univtac-v5-response-v2-120hz-index1-all8-test100-20261019-v2` 的 task protocols。
  FTP-1 继承该已批准派生；复制时不再次换算。
- 视频：外部工件 `response-v2-all14-recorded-20261012-v1/all14-overview.mp4`。
  附件的281个解码帧与其一致，MP4容器字节不同。它是 lift_bottle 的60Hz仿真记录离线回放，
  operator seed=17，非当前模型 encoder capture，也不是物理传感器录像。

[noise_baseline.json](../src/robotactile/noise_baseline.json) 保存上述两个正式批次的
catalog / protocol 来源 hash、各任务全部 materialized manifest 的 content hash、
rest hash、条件顺序 hash、cohort 及证据要求。它不包含模型权重、地址或凭据。
这是从既有冻结工件摘录的基准，不是一次新实验或验收报告；不要手工重算 hash 来放行偏离。

## 所有模型共同遵守的内容

1. Clean + F1–F7、T1–T3、C1–C2、A1–A2，共15个条件；14种故障均为 S5、index-1。
2. 同任务沿用 seeds `2026101021..2026101120`，每条件100个test rollout；operator seeds、
   条件顺序、双槽定义、task-bound calibration / rest 和整个计划窗口来自对应频率的冻结清单。
3. 完整 manifest 的全部参数受保护，包括动态事件、空间参数、时间常数、缺失策略和早停前缀。
   F1 gain `[0.04,0.12,0.30]`、F2 retained `0.005`、F3 coverage `0.85`、
   F4 最大动态面积 `0.90`、F6 mix `0.97`、A2 erasure `0.85` 仅为便于阅读的例子；
   完整 hash 才是机器校验依据。
4. 验收规则、输入 witness、noise validation 与 reset pairing 语义保留。
   模型身份、checkpoint、原生动作实现仍按各模型的独立授权和冻结 protocol 绑定；
   不强行复制 N0 的模型配置或 backend 配置 hash 到其他模型。
5. 支持的任务可取批准八任务的子集。缺少任务支持、光学响应前提或有效输入证据时如实披露，
   不换成 Clean，不通过调强 noise、改物理参数、筛选 seed 或增加重试制造对齐。

## 60Hz 与120Hz

120Hz 只采用已经批准的 `physical_60_to_120hz_v1` 派生。
F1 ramp 6→12帧仍为0.1秒，T1/T3 baseline 96→192帧仍为1.6秒，T2
72→144帧仍为1.2秒；连续时间常数保持不变，F6离散衰减系数相应换算。
事件由原seed与原60Hz时序生成后映射到120Hz，不能重新抽样或只更改 `sample_period_s`。
已有转换实现在 `kernel/sampling.py`，此基准没有新增转换算法。

保留 index-1 的约定：第0个观测不注入。若首帧时间为0，60Hz和120Hz的起始秒数
分别为16.67ms和8.33ms，相差一个120Hz tick；这是既有两批次的明确差异。
附件只展示约4.67秒，而正式任务有各自的冻结窗口，例如 lift_bottle 为8.33秒，
不能把视频片段长度当成后续实验预算。

其他频率、新任务或确需改变 reference 的模型，应报告缺少批准 profile，并取得具体授权。
不允许为了让视频逐帧更相似而修改已经运行的 N0、ACT 或 FTP-1。

## 新批次入口

`prepare_noise_batch.py` 在创建新输出目录前检查 canonical contract、模板噪声和cohort，
物化后再次检查完整协议，记录 `manifest.json.noise_baseline`。
此现有准备器仍是 N0 的60Hz入口，不因增加门禁而成为通用120Hz模型启动器。
ACT、FTP-1及后续模型的准备器须复用批准的冻结 manifests，并在生成 queue 或部署前调用：

```python
from robotactile.noise_baseline import require_baseline_protocol

# document 为新模型已绑定的完整单任务 protocol；只检查，不改写参数。
baseline_receipt = require_baseline_protocol(document)
# 将 receipt 放入新 batch manifest；然后才允许继续现有 queue 准备流程。
```

该函数只接受批准的60/120Hz任务参数与cohort，比较所有条件完整manifest、rest、顺序和
证据规则。不匹配即抛出具体字段错误；没有“忽略”“自动修正”或自动增加重试的选项。
新增自定义准备器必须接入此函数；库的通用历史编译与读取接口本身不强制新规则。

历史 `FrozenProtocol.load/from_dict`、已有 queue 恢复、controller、publisher、worker
不接入本次新门禁，以免改变已有运行和accepted身份。准备通过也不构成部署或启动授权。
本次仅落地本地规则与新批次入口，没有部署、启动、重跑、追加测试或审计。

## 论文与结果解释

统一的是同一套扰动机制、剂量、时间规则和配对seed。模型轨迹改变接触面积、接触时刻及
实际曝光，因此不能保证每帧RGB、接触触发率或成功率相同。
实际输入与生效范围依据正式工件中的policy-boundary witness、source/delivery时间和
noise验证结果说明；未触发、输入缺失和模型任务失败分开报告。
不以该离线视频代替所有模型实际输入证据，也不为得到某种性能下降而调参。
