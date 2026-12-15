# 14 noise：mechanism-driven v2

> 历史 v2 实现说明，保留用于兼容与冻结工件解释。下述“新/当前”指 v2 交付时点；
> 当前选定模板与 variants 见 [dynamic-noise-v3.md](dynamic-noise-v3.md)。

新合同 `robotactile_shared_noise_contract_v4` 编译 `mechanism_driven_v2`。
旧 v3 严格编译原 v1 九类机制，静态 v2 schema 不升级；这些分支只承担冻结工件兼容。
新机制、seed、计划窗口、时钟、初态/reset、驱动、上下界及参考哈希进入 manifest hash。
不改旧实验，不部署、不启动正式实验；工程参数尚未由真实硬件标定。

## 统一入口

使用 `materialize_noise_contract()` 与 `examples/protocols/mechanism_driven_v2.json`。
模板保持 index-5、六帧 ramp、S5 base dose，仍需绑定 task/cohort/reference，不是启动授权。
既有显式 `start_index=[0,1]` 支持保持不变：仅按 task/seed 抽样一次，不按帧重抽。
相同 base dose 不等于相同有效剂量；未来新实验需要独立 lineage，不替换旧 manifest 字符串。

## 完整机制

| Noise | 实现 | 强度和物理边界 |
|---|---|---|
| F1 | 相关照明/通道响应驻留与转场 | 共模 gain 乘数 0.6–1，通道 0.7–1；驻留 0.5–2s、转场 0.1–0.4s；原 gain 只减不增，offset/ramp 不改 |
| F2 | 固定缺陷核心与负载驱动的外围扩张 | 原 support 内空间权重保留，外围额外失敏面积上界 25%；加载 0.25s、卸载 1s；不自由漂移、不自愈 |
| F3 | 膜内涂层损伤/局部脱层的附着边界弯曲 | 永久 core 保留；可信局部运动驱动短边 7.5% 的最大弯曲、0.4s 响应；只松弛可逆外围，记录新增面积/实际 contact overlap |
| F4 | 固定失响应区/原全帧黑图 | 静态，不移动、不恢复 |
| F5 | 接触加载门与 shear 代理驱动的局部膜响应 | 方向响应 0.2s；有效接触成熟后 base–1.1×base，建立/卸载门控；区域外 identity，正 Jacobian、内部支持域；无折叠或裁边补救 |
| F6 | 快速加载与两分支残留恢复 | 65% 原恢复分支、35% 20s 慢分支；S5 原恢复为 10s，输出 mix=.97 不变；保留 history support 和缺失历史策略 |
| F7 | 固定饱和 knee/曲线 | 参数静态，真实输入负载自然改变饱和区域，不随机改 knee |
| T1 | 原共同 source delay +队列积压 | baseline +0–2s；积累 2–4s、驻留 0.5–1.5s、排空 2–4s，回到 baseline 而非零；排空明确丢弃积压，不生成未来/倒序 source |
| T2 | 多段冻结与真实恢复 | S5 nominal 48、实际 48–96 帧；恢复 4–12 帧直接取新帧；每段独立 source，尾段 censor 而非缩短 nominal |
| T3 | 固定延迟侧相对 skew +积压 | 同 T1 的增量；参考侧即时，不换身份、不变成共同延迟 |
| C1 | 固定传感器互换 | 静态，不随机换回 |
| C2 | 相机相对膜 loose-mount slip/stick 刚体变换 | 保留原平移，加 8–20px 垂向滑移、1–3°转动；0.15–0.5s 过渡、1–3s 驻留；显式 seeded synthetic mechanical events，不冒充机械测量 |
| A1 | stream absence | 静态；模型零填充不等于传感器实际黑图 |
| A2 | 非周期、不等长 burst/recovery | 完整计划窗口 erased count 精确保留；不按 policy query 对齐，不按实际终止时长重排 |

RGB/rest、source time、contact phase 只能提供工程 contact/shear 代理，不是力/剪切真值。
F3 是可见膜涂层损伤的 optical surrogate，不是隔着不透明膜直接看见外部泥污。
驱动不足不凭空生成运动；无接触时不为“更难”强制最大形变。
C2 使用合成机械激励，不把接触质心运动当作相机位移；超出视野部分明确 rest fill，无 wrap-around。
F3/C2 可能增大污染面积/视野缺失，不能称为等剂量对照。
T1/T3 baseline 360 帧在 60Hz 才是 6s；秒数由实际 cadence 换算，不能套用到任意采样率。

## 时间和证据合同

光学/C2 按 source time 推进；重复时间不推进，倒序拒绝，新 episode 重建状态。
传输事件按 dense delivery index，与 policy query 次数和 wall clock 无关。
事件在完整窗口冻结，提前结束只执行前缀；不延长 native episode 凑暴露量。
`StreamingFaultSession.last_diagnostics` 只作 evaluator sidecar，不进入 observation。
记录 source age、warmup/tail censor、光学参数、C2 pose/border fill，绑定 Clean/delivered/manifest hash。
独立 reference 不调用 injector；改写已编译参数、过界形变、错配 profile 均拒绝。

## 输入样例与验收

样例显示 Clean → kernel delivered → N0 preprocessing reconstruction。
缺失 payload 保持 null；N0 `zero_fill_v1` 的零图仅在模型边界重建显示。
没有真实 forward witness 就不能称为 actual encoder capture，更不能证明 task success。
现有 lift_bottle 录制仅 4.867s，不能完整呈现 6–8s 延迟或 20s 恢复；较长合成测试只验证算法性质。
故障强度守恒/增强不保证任务 SR 必然降低，闭环和硬件评估另需授权。

```bash
PYTHONPATH=src .venv/bin/python -m pytest -q tests
.venv/bin/ruff check src/robotactile tests
```

验收包括 14 类合同 round-trip、四静态类 hash 不变、旧 v1 regression、source causality/cache、
clock/reset、F2 原核心、F3 永久 core、F5 no-fold/成熟峰值、F6 双时间常数、事件 censor/exact count、
独立 delivery validation、原生关键帧 hash 和离线边界重建。只报告实际执行的测试。
