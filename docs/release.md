# 源码发布准备

RobTouch 使用独立的 [yanglei18/RobTouch](https://github.com/yanglei18/RobTouch) 仓库。
首个版本作为私有开发预览保留。历史源码基准为
`017689559f0335bc6210d06079c939d573913c83`，原仓库本地标签为 `cvpr-20261115`。
新仓库从独立快照开始，原仓库的本地标签及历史提交不随之上传。
公开前仍需确认[主表数据来源与权重身份](snapshot-metrics.md)。

## 2026 年 11 月历史记录

2026-11-15 的交付是开源准备中的**本地源码候选**，不是已验收发行版。
整理阶段未运行测试、构建、联网审计或实验，未 tag、部署或发布；
已有工作区改动在候选中保留，提交和推送按后续独立授权进行，具体版本以 Git 为准。
历史发布和运行批次不由本记录改写。
保留的 `0.1.0a3` 是历史包元数据，正式发布需明确目标和未占用的新版本。

## 当前候选的交接

- 面向首次使用者的 [README](../README.md)、[代码地图](code-map.md)、
  [外部资产](external-assets.md) 与 [贡献指南](../CONTRIBUTING.md)。
- [论文复现材料](paper-reproduction.md)：四模型版本与权重pin、30个task科学配置摘录、
  450条实测条件汇总，以及可直接导出既有结果表的入口。闭环重跑缺口独立标注。
- 共享 kernel、协议、模型适配、控制、监控和结果读取接口；核心四模型为 N0-TWAM、
  ACT、FTP-1、N0-VTLA。mixed8 是 N0-VTLA 本地自训身份，不能称作官方权重。
  可选 Dream-Tac 适配不代表本次正式评测。
- 最新正式基准为 [v5-response-v2 / S5 / index-1](noise-baseline.md)；
  历史模板、兼容 namespace、factory path 与冻结工件继续保留其身份。
- 执行说明见 [复现部署](reproducible-deployment.md)，扩展接口见
  [二次开发](development.md)，历史控制恢复与源码来源分别见
  [控制基线](control-baseline-63f.md) 和 [provenance](provenance.md)。

源码整理前的备份保存在代码树外
`../RoboTactile-next-artifacts/opensource-preparation-20261115/source-before.tar.gz`；
该路径是维护者本地记录，不是公开下载资源。源码、外部权重、运行 archive 和
结果工件是不同身份。本次只变更本地源码，不操作服务器上的 worker、ledger 或运行配置。

## 尚未完成的发布条件

当前没有本次候选的测试、构建或 CI 通过记录。CPU、Torch、分发包、原生模型、
Isaac、encoder capture、closed-loop 与正式 cohort 的证据需分别记录，不能以旧日志替代。
历史 depth 显示缓冲行为等既有限制不因本次整理被视为修复。

完整复现仍需环境版本、模型权重、task assets、reference／calibration 与可共享输入包。
正式对外前还需明确维护者安全联系方式、版本号和最终发布动作。
来源记录及第三方 notices 保持原样；源码整理不补发外部组件或权重的分发授权。

以下命令仅供后续明确授权后的验证与发布流程，不是本次已执行结果。

## 源码快照

本地分享源码可使用标准库脚本导出 source snapshot：

```sh
python3 scripts/export_source.py --output /absolute/outside/repo/robotactile-next-source.tar.gz
```

脚本按公共源码目录白名单导出，并生成逐文件 SHA256 清单；排除环境、状态、权重、
缓存、AGENTS 和私有中间文件。这是源码交接，不执行 wheel 构建、测试、部署或发布。
实际导出路径和执行结果以本次交付记录为准；不能把文件清单当作回归或运行验收。

本次整理将根目录 `temp/` 与 `.playwright-cli/` 中的14个中间文件移到外部工件目录，
保留原文件；忽略规则和分发范围排除这些路径。历史实验工件不因此被删除或改写。

## 分发范围

wheel 分发 `src/robotactile` 与包元数据、许可证；sdist 的白名单由
`pyproject.toml` 定义，包括源码、测试、示例、文档和 notices。
模型适配器不等于外部模型实现：外部 repository checkout、权重、Isaac、cuRobo、
数据集、私有部署配置、历史 runs、环境、cache 与大型原始实验工件均不打包。
`examples/reproduction/results/` 中明确注明来源与快照范围的小型实测CSV作为论文材料
随源码交付；这些汇总不替代原始输入/输出证据。它们不包含论文Clean换算值。
除目录白名单外，构建配置还显式排除 token／SSH 私钥、模型权重、NumPy 数据文件及
SQLite 状态；`.gitignore` 同步防止常见误提交。`scripts/check_release.py` 在获准构建
后核对实际成员，不能仅凭忽略或排除规则声称已验证本轮包内容。源码分发同时保留
`.editorconfig` 和 `.gitattributes`，不额外改写 frozen source archive。
基础依赖及可选 extras 以 `pyproject.toml` 为准；外部模型与 runtime 由使用者根据
各自条款另行安装。Torch 测试环境与真实模型环境须区分。

来源与历史声明的已核验范围见 [provenance.md](provenance.md) 和
[THIRD_PARTY_NOTICES.md](../THIRD_PARTY_NOTICES.md)。维护者审查实际分发内容的
attribution 和具体来源疑点；本记录不提供新的许可或独立法律结论。

## 本地构建与验收

在任务允许构建与验证时，在独立环境安装开发和预览依赖，从仓库根目录执行：

```bash
python -m pip install -e '.[dev,preview]'
python -m ruff check src/robotactile tests examples scripts
python -m pytest -q tests --junitxml=../RoboTactile-next-artifacts/release-candidate/tests.xml
python scripts/check_test_results.py ../RoboTactile-next-artifacts/release-candidate/tests.xml --allow-missing-torch
python -m robotactile.cli --help
python examples/deployment/prepare_noise_batch.py --help
python -m hatchling build -t wheel -t sdist -d ../RoboTactile-next-artifacts/release-candidate/dist
python scripts/check_release.py ../RoboTactile-next-artifacts/release-candidate/dist
```

为每次候选替换唯一输出目录，保留日志和失败证据。构建步骤可能需要网络安装依赖；
离线环境应先准备相应依赖。准备 batch 必须显式提供 `--contract` 及规范绝对 POSIX
路径的 `--remote-outputs`、`--remote-source-root`、`--remote-state-root`；
通过可重复的 `--proxy-jump-exclude-node` 配置代理跳转例外，不依赖私有节点默认值。
其余输入以 `--help` 为准。参数 help 不启动模型。

验收应覆盖以下不同层次，并在交付中注明哪些已实际执行：

- Python 3.10 和 3.12 的 CPU 测试与 preview 依赖路径（含 headless OpenCV 的
  reference resizing、采样分析和归一化回归，缺少 `cv2` 不允许 skip）；Ruff 和 CLI help。
- 独立安装 CPU Torch 的测试环境，运行需要 Torch 的回归，列出 skip 与版本。
- wheel／sdist 均可构建；检查实际成员、许可证、README、sdist 文档与原始模板，
  比对源码／模板字节，排除环境、symlink、缓存、凭据、模型与生成结果。
- 在干净环境安装生成的 wheel，确认包 metadata、导入和已安装 CLI 入口；将 sdist
  解到独立临时目录后重建 wheel，确认源码分发所需文件齐备。

CI 定义的检查是未来运行合同，只有对应提交的成功日志才是 CI 通过证据。
工作流采用只读权限、固定 action commit 和禁用 checkout 凭据持久化；没有发布或部署 job。
设计参考 [GitHub Python CI](https://docs.github.com/en/actions/tutorials/build-and-test-code/python)
及 [GitHub Actions 安全说明](https://docs.github.com/en/actions/reference/security/secure-use)。
`scripts/check_release.py` 检查 wheel／sdist 内容与源码 parity；
`scripts/check_test_results.py` 检查测试报告，CPU 任务仅允许指定的 Torch skip，
Torch 任务要求零 skip。具体调用与环境矩阵以 `.github/workflows/ci.yml` 为准。
CPU 和包验收不证明真实模型加载、Isaac、encoder capture、closed-loop 或正式结果。

## 正式发布的交接

完成检查后记录准确 Git SHA、工作树状态、Python／依赖版本、测试与 skip 摘要、
构建命令及 wheel／sdist SHA256。最终源码改动后应重新构建对应候选，不能沿用旧 hash。
提交描述与 release notes 说明行为变化、兼容性和未验证边界。

得到明确发布授权后，核对目标仓库或包索引、选定新版本并更新相应 metadata／lock，
再次验证最终候选，然后按授权范围进行 commit／tag／push／上传。没有发布授权时，
交付本地候选、验证记录和剩余限制即可；不得以发布准备为由启动实验或部署。
如果本轮未构建，则交付文档与未验证范围，不把旧候选或历史测试记录当作当前候选。
部署和监控入口见 [deployment-entrypoints.md](deployment-entrypoints.md) 与
[monitoring.md](monitoring.md)，控制机制见 [control-lifecycle.md](control-lifecycle.md)；
源码发布不要求重部署现有运行批次，也不改变其 frozen queue、manifest 或 accepted 结果。
