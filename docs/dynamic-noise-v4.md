# Visible dynamics v4（本地、未部署）

入口为 `examples/protocols/mechanism_driven_v4.json`，shared schema v6。
统一 `start_index=1`；第 0 帧仍 Clean。只显式升级 F3/F5/C2/T1/T3/A2 为
`mechanism_driven_v4`，F4 使用独立面积 profile。F1/F2/F6/T2 保留 v3 机制；
F7/C1/A1 保持原本静态机制，不为“动态”而制造闪烁。
旧合同文件、旧 registry/profile 的内核行为和历史结果不改，不迁移当前批次。

## 一个时钟，不混用 physics tick、模型 query 和 dense frame

- `dense_observation_period_s = physics_steps_per_action / sim_hz`。
  该步数已经是实际 physics ticks，不再重复乘 decimation。
- 原生 N0 training action 为 2/120 秒，即 **60Hz**；retrained N0 为 12/120 秒，
  即 10Hz；ACT 原生 1/120 秒。模型一次 query 产生若干 actions，不改变这个时钟。
- 修复了 N0 training 的 `convert_raw_observation` 仍写入 120Hz 时间戳的问题。
  时间戳取自 dense index 与 backend cadence，不从 SSH、RPC 或 wall time 推导。
- v6 合同显式声明 dense 60Hz；新准备流程从同一个 backend config 推导 cadence，
  不再复制旧 F1 manifest 的 period。声明不匹配则拒绝，不偷偷换算参数。
- 所有新版 manifest 都携带 `clock_basis=dense_observation_source_time`，
  StreamingFaultSession 在所有 fault family 检查实际 clean 输入 cadence。
  时间故障仍以整数 source map 取历史帧，连续形变使用相同来源的秒数。
- 历史 kernel profile 默认和 manifest 字节不升级。旧运行 archive 不变；
  本地修正后的 N0 backend 不应搭配声明 120Hz 的旧冻结合同重新运行。
  loader 在启动模型/模拟器前检查所有显式声明的 period（包括旧合同），
  避免非 temporal fault 静默按两倍时间更新。历史精确复现必须保留原 archive，
  后续实验需新 manifest/source hash。

## 参数与机制

| Noise | 新参数 | 机制 / 约束 |
|---|---|---|
| F3 | outward lobe 最大短边 `.22`，切向宽 `.50W`，新增 mask ≤全图 `.10`；attack `.08s`，release `.90s` | permanent calibrated core 不移动不缩小；只有可信接触运动驱动附着边缘外扩；反转经零幅度连续换侧，停止后回落 |
| F4 | **50–90%**；transition `.30–.55s`，端点驻留 `.15–.25s` | 固定 50% 失效 core，外围最多 40% 间歇失效；smoothstep，seed/slot 确定，不逐帧独立随机重画 |
| F5 | 基准位移 `.20` 短边，成熟增益 `.35`，上限 `.27`；support `.48`；attack/direction `.12s`，release `.40s` | 可信接触驱动 shear/distortion；保留 no-fold 检查与原接触/运动门 |
| C2 | 保留 `[96,0]px` 基准偏移；垂直 slip `24–36px`，旋转 `3–6°`；transition `.15–.30s`，驻留 `.35–.80s` | 同向 slip/stick 松动支架的工程近似；平滑过渡、rest 填边、不循环卷绕 |
| A2 | **85%**；普通 burst `8–14` 帧，长 burst `18–24` 帧约占 burst 数 10%；真实恢复 `2–3` 帧 | 完整窗口整数配额；恢复帧为当前真实输入，缺失帧为结构缺失、模型边界按既有 zero-fill |
| T1 | 基础 delay `96`，extra `0–72`；rise/hold/drain=`96/24/48` 帧 | 两 sensor 同一队列；取 `max(0,index-delay)`，source 不回退、不用未来帧 |
| T3 | 同 T1 的 `96–168` 帧；左侧保持当前帧、右侧延迟 | 明确 inter-sensor skew；不是左右同时延迟 |
| F1/F2/F6/T2 | 保留 v3 参数与机制 | 只用新统一时钟解释帧/秒；F1 六帧 ramp=0.10s，T2 nominal 48 帧=0.80s |
| F7/C1/A1 | 不增加动态模式 | 保留饱和、identity misrouting、缺失语义 |

F3 的 `.85` 是 task-bound contact coverage 目标，不是“全图 85%”。新增 lobe
可能受图像边界裁切、接触位置和 motion gate 限制，不能承诺每段输入新增同样面积，
也不能在线强制扩大剂量以达到可视化阈值。动态 response/texture 与附着几何的变化应分别看待。
这些参数是物理机制约束下的工程 surrogate，尚未做实物传感器标定。

## 窗口、配额与可比较性

A2 300/500/600 个 active frame 的 erasure 数分别为 **255/425/510**。
只有整数配额且能满足 burst/recovery 约束的计划窗口可编译；过短或不可行窗口明确拒绝。
提前结束只执行已冻结计划的 prefix，不重采样、不强凑实际终止前 85%。
85% 与普通 burst 1–4 帧、恢复 2–3 帧不可同时满足，因此普通 burst 明确为 8–14。

T1/T3 的 168 帧周期=2.8s，delay 1.6–2.8s。它解决旧基础 360 帧在短任务中
长期 hold-first 的窗口问题，但**基础 delay 确实降低了**，不能称为所有剂量维度都更强。
应比较 fresh-source 推进、age 轨迹、时变扰动与实际闭环 task SR；视频不能证明 SR 下降。
起始暖机 hold-first 仍显式保留，不能用未来帧填补。

## 离线预览与验证

```sh
python examples/preview/render_dynamic_noise.py --help
python -m pytest -q tests/test_visible_contract_v6.py tests/test_visible_event_schedules.py tests/test_visible_spatial_dynamics.py tests/test_dense_source_clock.py
```

预览脚本仅运行 kernel；默认是明确标注的合成接触序列，可用 CLI 输入新的源文件。
保存 source hash、已编译 manifests、真实 source map/area 轨迹及视频解码检查。
F3 对比应旧新使用完全相同的 clean 输入和采样时钟；T1/T3 显示 source index/age，
避免把重复第 0 帧误称为“持续获取延迟输入”。
模型边界 zero-fill 的图示不等于调用 encoder、policy 或完成 closed-loop rollout。
本轮没有部署、没有启动正式实验、没有推断任务指标。

### 已录制的原生触觉输入

同一脚本支持 `--recorded-source`、`--source-receipt`、`--calibration-evidence`。
该入口检查原始 NPZ/数组/receipt 的 hash，复用绑定的 task-specific calibration 和
左右独立 rest reference，保留 RGB 字节、逐 slot depth phase、原生 source time、
vision 与 proprio。不使用合成接触图，也不重新估算图像接触标签；depth code 3 表示
局部卸载，不冒充全局 `RELEASE`。录制缺帧、时钟不一致或长度不足会报错，不补帧、
插值、循环或拼接来满足窗口。

```sh
python examples/preview/render_dynamic_noise.py \
  --recorded-source /path/to/lift_bottle_raw90.npz \
  --source-receipt /path/to/lift_bottle_receipt.json \
  --calibration-evidence /path/to/historical-preview/manifest.json \
  --active-frames 280 --source-hz 60 --display-stride 1 \
  --ffmpeg /path/to/ffmpeg --output /path/to/new-empty-output
```

本地已保存的 `lift_bottle/clean/90.hdf5` 衍生录制有 293 帧，实际选前 281 帧，
以原生 60fps 播放；280 active frame 对应 A2 精确缺失 238 帧。该素材是
**UniVTac/Taxim 原生仿真录制，不是实物传感器录制**。配套 rest 为官方 calibration
生成的 zero-indentation counterfactual，不是实测无接触样本；历史空间模板只读复用。
recorded 模式中的 F3 mask 附图也来自同一段录制的实际 kernel diagnostics，
不会追加合成运动视频。短片没有覆盖到的接触释放或长时间队列行为不算已验证，
此类视频仍属于离线重放，不是新版模型 encoder capture 或闭环 rollout。
