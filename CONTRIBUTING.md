# 贡献指南

先阅读 [README](README.md)、[代码地图](docs/code-map.md)、
[二次开发](docs/development.md) 与 [来源记录](docs/provenance.md)。提交小而可审查的改动，
说明触发条件、行为变化与实际验证；新增或复制代码保留来源和第三方 attribution。

## 实现约定

沿用共享 kernel、现有 public API 与统一编译入口，不在模型适配器中复制 fault 算法。
新增可复用模块放在 `src/robotactile`，可移植示例放在 `examples`；
部署和运行沿用 `deploy`／`batch-serve`，监控沿用 `dashboard`／`gpu-collect`。
控制层职责及隔离约束见 [控制生命周期](docs/control-lifecycle.md)。

完成一个实现闭环后统一验证；仅为具体失败追加诊断。新增行为应配有意义的回归测试，
不要为简单文档或整理改动添加镜像实现的测试。遵循 `.editorconfig` 与 `.gitattributes`，
不为局部改动执行无关的全仓格式化。已有未提交改动必须保留。

## 冻结实验与外部资产

新正式批次遵守 [统一扰动基准](docs/noise-baseline.md)。已有 frozen protocol／manifest
的 task、checkpoint、dose、时序、rest、calibration、cohort、seeds 和结果选择规则不能
在诊断或提速时更改。获准的科学配置变化使用独立版本；纯调度调整保留科学配置并记录
新的 execution lineage，不覆盖原结果或失败工件。模板和代码贡献不授权启动实验。

外部环境、权重和输入按 [外部资产](docs/external-assets.md) 显式配置。
日志、视频、构建产物和验收记录写入代码树外。不要提交凭据、环境、cache、模型权重、
私有部署配置或实验数据。schema、registry、factory path 和文件 hash 可能参与冻结身份，
重构时应保留原批次读取能力。

## 开发验证

使用 Python 3.10+ 和独立环境安装 `.[dev,preview]`。以下是后续获准验证时的命令，
不是本次开源准备的执行记录：

```sh
python -m pip install -e '.[dev,preview]'
python -m ruff check src/robotactile tests examples scripts
python -m pytest -q tests
python -m robotactile.cli --help
python examples/deployment/prepare_noise_batch.py --help
```

CPU CI 需要 preview 中的 headless OpenCV，不能因缺少 `cv2` 跳过 reference resizing、
采样分析与归一化回归；需要 Torch 的路径使用单独兼容环境并报告 skip。
分发包检查与 CI 矩阵见 [发布准备](docs/release.md)。CPU、离线重建、encoder capture、
closed-loop 与正式结果应分别报告；旧日志不能证明新源码通过验证。

本次源码整理未运行测试、构建、联网审计或实验，未 commit、push、部署或发布。
后续验证与提交按明确任务范围执行；用户要求不测试时如实记录未验证范围。
需要提交时使用 Conventional Commits，提交与 PR 不自动授权部署或发布。
安全问题按 [SECURITY.md](SECURITY.md) 处理。
