# F2/F7 response-v1：本地响应机制修订

显式入口：`examples/protocols/mechanism_driven_v5_response_v1.json`。
沿用 schema v7、`mechanism_driven_v5` 和同一 kernel；仅 F2/F7 使用
`optical_rest_failure_v1` registry。旧 registry 仍执行旧算法，不原地升级冻结
manifest，不新增调度层。其他 12 类 manifest 与 v5 一致。

本次是用户授权的故障机制变化，不是等剂量的动态性消融。
F4 仍为 50–90%，A2 仍为 85% 源帧丢失，start_index=1，cold0 Clean。
未部署，未启动新实验，不改运行中批次、accepted 结果或重试次数。

## F2：失响应核心与减敏过渡区

输入 `I` 是当前完整 RGB，`B` 是该侧 hash 绑定的无接触 **raw rest RGB**。
固定核心内逐字节输出 `B`，不是 marker-free 插值场，也不是统一灰色/黑色。
因此恢复的是背景中固定的纹理与 marker，而不是当前接触导致的 marker 位移。
核心外沿既有空间权重和 v5 外围动态渐变衰减完整 `I-B`，支持域外完全不变。
不再在最后将当前 marker 或保护圈复制回来。

核心响应增益是零；保留的 `.005` 是外围减敏参数，不代表核心仍保留 .5% 信号。
固定核心与 F4 的完全失响应有部分机制重合，区别是 F2 的空间渐变和动态外围；
不得宣传为互不重叠的故障类别。

## F7：固定平台，不是回到无接触背景

对每侧从同一个固定 raw rest `B` 构造平台图（RGB 归一化为 0–1）：

```
P = B + 0.15 * (1 - B)
knee = 0.002
transition_width = 0.002
```

`P` 只依赖 rest 和数字上限，不能按当前接触的颜色、方向或当前 marker 重新取值。
它是固定的空间参考图，不是整幅图只有一种颜色。
用 marker-free optical residual 的范数 `q` 作为响应代理：

- `q <= .002`：当前 RGB 原样保留；
- `.002 < q < .004`：smoothstep 将完整当前 RGB 连续混合到 `P`；
- `q >= .004`：逐字节输出量化后的固定 `P`，包括该区域当前 marker 所在位置。

沿用接触阶段门控；故障窗口外和无接触阶段不改输入。没有独立的 marker 回填通道。
高响应区域的边界仍可以随接触变化；固定的是区域内部的输出，并非整个传感器盲化。
无法可靠估计响应的位置不能用占位值冒充载荷证据。

**物理证据限制：**当前没有该传感器实测的高载饱和场。
15% headroom、阈值和 smoothstep 是显式、可复现的工程 surrogate，
不是硬件校准结果，也不能声称复现了某种材料的真实饱和曲线。
现有 rest 是官方零压入校准场；“绑定了 rest”不等于“标定了高载平台”。

## 必要验收与离线比较

核心验收：F2 核心等于 raw rest、区域外 identity、marker 无旁路；
F7 低响应 identity、高响应固定平台、不同高响应色方向不改变平台、
过渡有限连续、正确使用左右侧各自 reference。
独立 validation 重建公式，不复用 production delivery 作为正确性 oracle。
新 registry 不支持无关 operator，不改旧 registry 语义；manifest roundtrip 保持稳定。

真实录制对照采用已保存的 UniVTac/Taxim 原生仿真触觉输入，
不是手工合成素材，也不是实物传感器测量。旧新同 source、同 rest、同 seed、
同 60Hz 时钟和实际 adapter 抽帧规则。现有最长录制仅约 4.87 秒；
不用循环、补帧或改帧率伪造长录制。

Clean、F2-old/new、F7-old/new 五路在同一设备重新运行真实预训练 VAE，
各条件、各分支独立 streaming cache，不拼接历史 feature。
核验 native encoder 输入哈希、cold 相同、finite 和 geometry。
报告与 Clean 的距离、新旧差异和残差时间变化；差异增大不等同 task SR 下降。
`tactile_denoise=true` 下 observed global 编码也不等于生成的 policy global 条件。
实际视频、特征、测试结果写入独立 task artifacts，不覆盖历史视频或实验结果。
