# RobTouch

**Tactile robustness evaluation for robot manipulation**

RobTouch applies 14 time-varying tactile faults to policy inputs and records
how closed-loop performance changes relative to Clean. It includes a fault
kernel, model adapters, evaluation tools and historical simulation summaries.

[Snapshot metrics](docs/snapshot-metrics.md) · [Offline gallery](examples/preview/README.md) · [External assets](docs/external-assets.md) · [Extension guide](docs/development.md) · [中文指南](#中文指南)

> **Developer preview.** The archived counts support the table below. The
> manuscript uses a separate integer percentage matrix. Its connection to
> the original runs remains unresolved. Do not cite these snapshots as the paper table.

## Reconstruct the measured snapshots

Use Python 3.10+ from the source checkout. This command needs only the standard
library. It writes a new directory alongside the checkout and never starts a worker.

```sh
git clone git@github.com:yanglei18/RobTouch.git
cd RobTouch
python3 -B scripts/paper_reproduce.py tables --model all --output ../robtouch-results
```

Open `../robtouch-results/RESULTS.md` for the per-task matrix. Each accepted
group covers one task and seed under Clean and all 14 faults. Each task carries
equal weight. Unaccepted groups are excluded. Task sets and seeds differ, so
the rows do not establish a paired ranking.

| Historical simulation snapshot | Tasks | Accepted / planned | Clean | Mean over 14 faults | Mean relative drop |
| --- | ---: | ---: | ---: | ---: | ---: |
| N0-TWAM | 8 | 790 / 800 | 70.03% | 64.79% | 7.47% |
| ACT · UniVTAC | 8 | 793 / 800 | 35.54% | 21.71% | 38.92% |
| FTP-1 | 6 | 527 / 600 | 59.05% | 45.94% | 22.20% |
| N0-VTLA · locally trained mixed8 | 8 | 135 / 160 | 52.14% | 51.10% | 1.99% |

The [450 count records](examples/reproduction/results/measured-task-condition.csv)
cover 30 model–task pairs. See the [calculation rules](docs/snapshot-metrics.md)
for coverage gaps, zero denominators and how to recover the checkpoint and
protocol identity of each task. The archive lacks complete per-seed outcomes.

## Install and preview a fault sequence

The project keeps the `robotactile` Python namespace and `robotactile-next`
command for compatibility with frozen configurations. Install FFmpeg separately
to use the offline gallery.

```sh
python3 -m venv ../robtouch-env
../robtouch-env/bin/python -m pip install -e '.[preview]'
../robtouch-env/bin/python examples/preview/render_dynamic_noise.py --output ../robtouch-gallery
```

Open `../robtouch-gallery/index.html`. The default uses synthetic tactile RGB
and the [v5-response-v2 template](examples/protocols/mechanism_driven_v5_response_v2.json)
at 60 Hz, S5, with onset at index 1. A preview illustrates the perturbations.
Only a closed-loop run can establish policy performance.

## Extend or rerun

- Start with [the Python API](src/robotactile/api.py) for a policy, simulation
  backend or fault session. The [code map](docs/code-map.md) locates internal modules.
- Inspect a model with `python3 -B scripts/paper_reproduce.py describe --model act`.
  Read [the asset guide](docs/external-assets.md) before preparing a new run.
  Isaac, CUDA, checkpoints, task assets and calibration files require separate setup.
- Use the [frozen protocol guide](docs/noise-baseline.md) for timing and seed
  constraints. The included excerpts omit deployment-specific components.
- [License](LICENSE) · [Attribution](NOTICE) · [Third-party notices](THIRD_PARTY_NOTICES.md)
  · [Contributing](CONTRIBUTING.md) · [Security](SECURITY.md)

## 中文指南

RobTouch 从 RoboTactile-next 的历史版本 `0176895` 派生。当前提供开发预览，
保留原有导入名、CLI、冻结配置和包版本 `0.1.0a3`。上表由既有 accepted 计数重算，
与 CVPR 文稿存在差异。[统计口径](docs/snapshot-metrics.md) 说明了可复现范围。

## 安装

需要 Python 3.10+。从固定源码版本的 checkout 安装到独立环境：

```sh
python3 -m venv ../robotactile-env
../robotactile-env/bin/python -m pip install -e .
../robotactile-env/bin/robotactile-next --help
```

按用途追加 extras，例如 `pip install -e '.[gpu,zmq,preview]'`：

| Extra | 用途 |
|---|---|
| `dev` | pytest、Ruff 和构建工具 |
| `gpu` | NVML GPU 采集绑定 |
| `zmq` | ZeroMQ 模型通信 |
| `preview` | 输入预览与离线分析，含 headless OpenCV |

基础包不安装 Torch、CUDA、Isaac、模型权重或外部模型环境。控制／采集使用 POSIX，
远端部署目标为 Linux，维护端可使用 macOS；不声明 Windows 控制支持。
完整环境和输入清单见 [外部资产](docs/external-assets.md)。

## 当前实验基准

正式鲁棒性评测使用 **v5-response-v2 / S5 / `start_index=1` / Clean + 14 faults**。
源合同为 [mechanism_driven_v5_response_v2.json](examples/protocols/mechanism_driven_v5_response_v2.json)，
SHA256 为 `e2b0346fff4a8f1b5b49d164438ed18e9e3308df39356ed209dac0d57a11ec2c`。
60Hz 沿用 N0 冻结 manifests；120Hz 沿用 ACT 已批准的物理时长派生，不能只修改 Hz
或将所有参数乘二。任务、cohort、seeds、rest、calibration 和证据门槛保留原冻结合同。

新批次准备必须调用 `require_baseline_protocol()`；完整规则见
[统一扰动基准](docs/noise-baseline.md)。模板不等于完整冻结实验，也不构成启动授权。
历史批次继续使用各自源码 archive 和 manifest，不因本地源码整理而更新。

## 模型入口

核心实验路径覆盖以下四模型；具体执行身份和完成情况以各自冻结工件为准。

| 模型 | 代码入口与身份边界 |
|---|---|
| N0-TWAM | `n0_twam`：独立 serving bundle 与 `official_websocket` 合同 |
| ACT / UniVTAC | `act`：官方 task/profile-specific ACT；与历史 StrictACT 路径区分 |
| FTP-1 | `ftp1`：task-specific UniVTAC checkpoint 与对应输入／动作合同 |
| N0-VTLA | `n0_vtla`：官方适配路径与本地自训 mixed8 实验身份分别记录 |

**mixed8 是 N0-VTLA 的本地自训权重身份，不是新的 registry key，也不是官方发布权重。**
官方适配器的任务覆盖与 mixed8 的独立任务授权不可互换。
库内另保留可选 `dream_tac` 适配；其资产合同标记为 `user_supplied_unverified`，
不列为上述四模型已评测结果。注册目录见 [models.py](src/robotactile/models.py)，
资源要求见 [外部资产](docs/external-assets.md)。

## 从准备到结果

四模型的历史权重、冻结参数、结果来源及重跑缺口见
[历史实验材料](docs/paper-reproduction.md)。离线入口根据 450 行逐条件计数计算指标，
不引入论文 Clean 换算值。当前无法据此重现论文主表。

安装后统一公共命令为 `robotactile-next`，等价于 `python -m robotactile.cli`。
按 [复现部署](docs/reproducible-deployment.md) 准备完整输入，再选择对应入口：

| 阶段 | 入口 | 操作范围 |
|---|---|---|
| 准备 | [prepare_noise_batch.py](examples/deployment/prepare_noise_batch.py) | 现有 N0 60Hz 准备器；不是所有模型通用生成器 |
| 传输 | `robotactile-next deploy` | 传输声明文件，不安装外部环境、不启动 worker |
| 运行 | `robotactile-next batch-serve` | 唯一批次服务，启动 coordinator／fleet，可能启动 GPU worker |
| 监控 | `robotactile-next dashboard`、`gpu-collect` | 只读观察实验；collector 写本地 telemetry，不修改 accepted 或授权重试 |
| 读取结果 | `robotactile-next batch-snapshot`、`batch-summary`、`score` | 按原 ledger、publication 和冻结 validator 读取或重算 |

参数与命令见 [部署准备](examples/deployment/README.md)、
[部署入口](docs/deployment-entrypoints.md) 和 [监控说明](docs/monitoring.md)。
正式完成度以协议合格的唯一结果工件为准；进程存活、GPU 占用和模型加载不代表 rollout 完成。

## 代码与文档

- [代码地图](docs/code-map.md)：kernel、episode、模型、控制与结果模块职责。
- [二次开发](docs/development.md) / [贡献指南](CONTRIBUTING.md)：扩展接口与验证边界。
- [发布准备](docs/release.md)：源码候选、分发范围与尚未执行的验收。
- [协议历史](examples/protocols/README.md)、[response-v2](docs/optical-response-v2.md)、
  [控制历史基线](docs/control-baseline-63f.md)、[来源记录](docs/provenance.md)：历史机制与来源。

源码树保留源码、测试、可移植模板、文档及明确标注的论文汇总表。batch、权重、环境、日志、视频、原始结果与构建产物
放在树外独立目录，例如 `../RoboTactile-next-artifacts/<execution>/`，不覆盖历史记录。
历史工作区基准见复现材料。新仓库独立保留源码快照，不能以当前 Git 版本推断历史 worker 版本。

需要交接源码时，可用 [export_source.py](scripts/export_source.py) 导出带逐文件 SHA256
清单的 source snapshot，具体命令见 [发布准备](docs/release.md#源码快照)。该快照不是已验收发行包。

许可证与 attribution 见 [LICENSE](LICENSE)、[NOTICE](NOTICE) 和
[THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)；安全报告见 [SECURITY.md](SECURITY.md)。
外部模型、权重、数据和 runtime 遵循各自条款。
