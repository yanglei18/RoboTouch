# 部署示例与配置边界

日常入口只有包内的 `deploy`、`batch-serve`、`dashboard` 和 `gpu-collect`，见
[部署说明](../../docs/deployment-entrypoints.md)。这里的脚本提供协议准备和外部模型
边界适配，不是另一个调度器。运行 `--help` 不等于完成部署或模型验证。

从源码 SHA、外部依赖到准备、check-only、传输、launch 和结果读取的完整流程见
[同行复现部署](../../docs/reproducible-deployment.md)；扩展接口见
[二次开发](../../docs/development.md)。这些是后续操作模板，本轮文档整理没有执行
测试、构建、部署或启动。现有批次不迁移，新操作使用独立输出目录。

## 目录职责

| 文件 | 用途 |
|---|---|
| `prepare_noise_batch.py` | 使用显式 contract、输入证据和模型身份，准备独立冻结批次 |
| `n0_input_server.py`、`validate_n0_inputs.py` | N0 输入边界服务与证据校验 |
| `export_input_previews.py`、`univtac_task_capture.py` | 输入证据导出／录制；不以图像效果代替真实 encoder 或 task SR |
| `legacy_n0.py`、`legacy_models.py`、`legacy_retrained.py`、`legacy_univtac.py` | 与外部原生 runtime 的兼容适配；旧名字可能写入冻结 factory path，不能直接删除或改名 |
| `historical_pending.py` | 历史兼容数据处理；不是当前验收结果或重试授权 |
| `robotactile-supervisor@.service` | 由使用者按批准路径配置的服务模板 |

外部模型源码、权重、Isaac 和依赖由使用者另行安装。本仓库不提供真实 SSH 凭据、
服务器地址、checkpoint 或可直接运行的生产 queue／fleet。

## 可移植的批次准备

后续正式实验遵守 [统一扰动基准](../../docs/noise-baseline.md)。本准备器为 N0 60Hz
入口，要求批准的 response-v2 合同及同任务冻结模板，拒绝不同cohort或噪声参数。
其他模型准备器在 queue 写出和部署前必须调用 `require_baseline_protocol()`；
120Hz 直接继承 ACT 的批准派生，不可只把合同中的 Hz 改成120。

以下是准备命令模板，必须填入自己的真实且已授权输入；不能直接用占位值做正式实验。
请先阅读具体 contract 和 [归一化版本](../../docs/n0-input-normalization.md)。

```sh
python examples/deployment/prepare_noise_batch.py \
  --template "${TEMPLATE_BATCH:?set the template batch directory}" \
  --inputs "${INPUT_EVIDENCE:?set the recorded input evidence directory}" \
  --contract "${NOISE_CONTRACT:?set the explicit versioned contract file}" \
  --model-identities "${MODEL_IDENTITIES:?set the model identity file}" \
  --normalization-revision "${NORMALIZATION_REVISION:?set the approved normalization revision}" \
  --normalization-source "${NORMALIZATION_SOURCE:?set the approved native-source JSON pin}" \
  --output "${NEW_BATCH:?set a new external output directory}" \
  --seed-start "${SEED_START:?set the approved seed start}" \
  --test-rollouts "${TEST_ROLLOUTS:?set the approved cohort size}" \
  --port "${BATCH_PORT:?set the approved control port}" \
  --remote-outputs "${REMOTE_OUTPUTS:?set an absolute POSIX directory}" \
  --remote-source-root "${REMOTE_SOURCE_ROOT:?set an absolute POSIX directory}" \
  --remote-state-root "${REMOTE_STATE_ROOT:?set an absolute POSIX directory}"
```

所需输入包括模板的 queue／fleet、task-bound 触觉 reference／calibration、模型与
checkpoint 身份及对应原生 runtime。模板继承的设置不是通用默认值；必须按实际输入
准备，不能通过修改已冻结模板来修复运行批次。上例显式传入归一化 revision 和原生源码
pin；对于 response-v2（registry `optical_raw_response_v2`），必须设置
`NORMALIZATION_REVISION=uint8_fixed_255_v1`，并提供对应 `NORMALIZATION_SOURCE`
JSON 文件（字段 `path`、`sha256`、`base_sha256`）。准备命令只记录它，不安装或改写
原生文件。其他合同使用其已冻结 revision，不因套用示例而切换归一化。
`--template-fleet`、`--proxy-jump` 与可重复的 `--proxy-jump-exclude-node` 可显式设置
所选模板的基础设施路由，不能用私有主机默认值代替配置。

batch 目录、私有 host／token／identity 配置和生成 receipt 位于代码树外。它们通过
明确路径加载，不进入 Git 或源码包。准备批次不授权部署、重试或停止任何运行任务；
所有正式启动仍须使用该批次冻结文件和已获授权的唯一 `batch-serve`。

准备器生成的 token 路径是 `NEW_BATCH/control/node-tokens.json`；启动时应使用
这个真实产物。当前 CLI 没有 `deploy --check-only` 或 `batch-serve --launch`
参数：前者的本地检查可调用文档中的 `prepare_deployment()`，后者调用本身即启动。
准备器不生成 dashboard 配置，也不安装外部环境、原生 normalization 文件或权重。
