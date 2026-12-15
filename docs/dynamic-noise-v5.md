# Challenge dynamics v5：本地离线增强

显式入口 `examples/protocols/mechanism_driven_v5.json`，schema v7，
`mechanism_driven_v5`。沿用单一 `materialize_noise_contract()` 和原 delivery / validation，
不增加调度层。旧 v1–v4 profile 及运行批次保持原样；不自动升级冻结 manifest。

所有时间使用 dense source clock：N0 native 60Hz，`start_index=1`，cold0 Clean，
F1 六帧 ramp。以下是机械/成像机制约束下的工程 surrogate，不是硬件标定参数。
动态可见、VAE 响应、策略损害和 task SR 是不同证据层级。

## 已实现参数

| Noise | v5 参数与机制 |
|---|---|
| F1 | 保留 RGB gain/offset、非零响应与平滑转场；低响应驻留 2–4s，高响应 .5–1s |
| F2 | 保留固定 core/support 和 retained gain .005；外围扩张参数 .50、加载 .20s、恢复 1.25s；按实际新增面积验收，不把参数当实测面积 |
| F3 | 永久校准 core 固定，附着 lobe 切向宽 .65W；独立切向中心偏移最多 ±.08W，可靠二维运动的切向投影驱动，松弛 .60s；max bend .22、added area cap .10、attack .08s/release .90s |
| F4 | 固定 50% core、总面积 50–90%；transition .25–.45s，高面积 dwell .4–.8s、低面积 dwell .1–.2s；新显式 area profile |
| F5 | 保留 radius .48、base displacement .20、成熟上限 .27，release .60s；更宽 `(1-r²)^1.5` radial taper；接触门和 no-fold 保留 |
| F6 | mix .97、10s/20s 双恢复分支保留；buildup .075s，增强加载/卸载迟滞；最初残影建立也会变慢，不能保证每段更强 |
| F7 | 与 v4 完全相同，不追加动态 |
| T1 | 基础96、峰值168 dense frames；seeded accumulate72–108、dwell24–36、drain36–60 帧；同一队列作用于双侧 |
| T2 | nominal72帧，短hold72–86、长hold130–144帧，真实恢复4–12帧；窗口尾部按原计划 censor |
| T3 | 与T1相同包络，但仅右侧延迟，左侧实时 |
| C1 | 与 v4 完全相同，固定身份互换 |
| C2 | 基础平移[96,0]px保留；垂向slip32–44px、转角4–8°；transition .15–.30s、dwell .35–.80s，rest填边、不wrap |
| A1 | 与 v4 完全相同，持续缺失；model-boundary zero-fill 与源缺失分开记载 |
| A2 | 完整计划窗口精确85%；ordinary burst8–14帧、long24–36帧，真实恢复2–3帧；求解可行整数配额后冻结，不因提前结束重采样 |

### F3 的运动证据与永久 core

沿用相似度、改善量和幅度门。慢运动证据最小窗口仍 .10s，最大 .80s；
当前帧不再提供可信运动时转为释放，不借历史方向维持伪运动。切向 .60s 松弛控制
边界位置持续性，不把 .4–.8s 的目标形变时间误写成识别运动的启动等待。
core 的 center/slope/calibration 不动；只有与 core 附着的外部 lobe 变化。
图像边界裁切和接触位置可能限制实际剂量，不在线强制扩张去满足可视化指标。

### F5 对候选方案的安全修正

原建议 radius .55 与内部支持域约束冲突，因此仍用 .48，不关闭检查。
新 taper 在相同内部半径内权重更大，边界及导数连续。
其最大径向导数为1.5；最大位移 .27 给出 Jacobian 下界
`1 - 1.5 * .27 / .48 = .15625 > 0`。验证器独立重建同一数学契约。

### 时间事件与比较边界

T1/T3 source index 不回退、不读未来；每 dense frame 最多前进3帧。
dwell 是固定延迟而非冻结；起始缺少历史时仍明确 hold-first。
记录计划平均延迟和实际平均 source age，不能把随机队列称为等平均lag对照。
短录制只能覆盖有限 warmup/队列阶段，稳态评价需要更长连续真实录制，不能循环补足。

A2 280/300/500/600 active frames 的 erasure 分别为238/255/425/510。
不满足整数配额或burst/recovery边界的窗口明确拒绝；实际终止只取冻结prefix。
85%源帧缺失不代表模型20Hz抽帧后的比例也必然85%，须另行报告。

F1/F4驻留、F2/F5支持域、T2持续时间等改变有效剂量，不是纯动态性消融。
F7/C1/A1 通过相同输入下的 manifest/输出对照保持不变。

## 可复用离线入口

```sh
PYTHONPATH=src python -m pytest -q tests/test_challenge_contract_v7.py tests/test_challenge_optical_v5.py tests/test_challenge_schedules_v5.py
python examples/preview/render_dynamic_noise.py --help
python examples/preview/analyze_sampled_noise.py --help
```

视频显式传 `--contract examples/protocols/mechanism_driven_v5.json` 与
`--comparison-contract examples/protocols/mechanism_driven_v4.json`，沿用原录制的
`--recorded-source` / receipt / calibration，不使用合成替代或补帧。
旧新同源、同seed、同reference、同dense时钟。真实录制为 UniVTac/Taxim 原生仿真数据，
不是实物传感器测量。视频显示原始kernel RGB/缺失边界；输入张量另经真实adapter抽帧、
resize/channel/BF16，真实预训练 VAE 特征单独验收，不将视频等同编码器输出。

离线分析可用 `--codes` 指定全部14类；A1/A2必须显式提供
`--zero-fill-native-shape H W 3`，复用现有模型边界适配，仅填模型输入，不填源历史。
元数据保留缺失标记与source index=-1，避免把zero-fill称为真实触觉帧。
