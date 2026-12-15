# 代码地图

统一命令入口是 `robotactile-next`（`robotactile.cli:main`）；开发导入面是
`robotactile.api`。这是 developer-alpha API，复现应固定源码 SHA 和实际 archive hash。

| 位置（相对 src/robotactile） | 主要职责 |
|---|---|
| `kernel/` | fault 算子、因果状态、manifest、rest、calibration 与采样网格 |
| `noise_contract.py`、`noise_baseline.py`、`noise_baseline.json` | 版本合同编译与新批次基准门禁 |
| `protocol.py`、`engine.py`、`session.py`、`runner.py` | 冻结协议、episode 执行、fault delivery 与运行边界 |
| `models.py`、`adapter_config.py`、`registry.py` | 显式模型目录、配置解码与运行资源注入 |
| `model_support/policies/`、`model_support/assets/` | 模型观察／动作适配与外部资产身份校验 |
| `model_support/closed_loop/`、`model_support/execution/` | policy/backend 接口与 action execution 合同 |
| `integrations/univtac_backend/` | UniVTAC 任务 registry、模拟器生命周期、观察、reset 与 hooks |
| `deployment.py`、`fleet.py`、`batch_service.py` | 声明式传输、fleet 与唯一批次服务 |
| `controller.py`、`coordinator.py`、`supervisor.py`、`worker.py` | 调度推进、RPC、worker 生命周期与资源隔离 |
| `ledger.py`、`publisher.py`、`batch_records.py` | 执行账本、publication 与 accepted 记录读取 |
| `noise_validation.py`、`input_validation.py`、`scoring.py` | 输入／delivery 证据校验与离线评分 |
| `dashboard/`、`operations/` | 只读展示、GPU telemetry 与运维接口 |

仓库的 `examples/deployment/` 和 `examples/preview/` 放置可移植准备／预览示例；
`examples/protocols/` 保留版本化模板；`tests/` 与 `scripts/` 提供回归和开发／分发检查。
这些示例不包含完整生产 batch，也不提供外部环境的一键安装。

控制主流程以当前 `controller.py` 的调用关系为准；`controller_*.py` helper 仍保留，
不能将历史拆分方案当作当前运行拓扑。历史恢复边界见
[control-baseline-63f.md](control-baseline-63f.md)，隔离约束见
[control-lifecycle.md](control-lifecycle.md)。展示和普通轮询不应新增实验修复或重试副作用。

四模型和 mixed8 身份见 [README](../README.md#模型入口)。
legacy compatibility namespace 与 factory path 保留，可能被冻结配置、历史 archive
和外部调用方引用，不能仅按名字包含 legacy 就视为废弃代码。
原生源码、权重、Isaac 环境与 task-bound 证据属于 [外部资产](external-assets.md)；
实验结果、环境和私有运维材料不属于源码分发内容。

扩展接口见 [development.md](development.md)，执行顺序见
[reproducible-deployment.md](reproducible-deployment.md)。
