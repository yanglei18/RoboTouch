# RobTouch external assets

The source package includes model adapters and reference metadata. For a GPU
rerun, bring your own software and assets from authorized sources. Download
availability and redistribution rights remain unverified. See the
[upstream revisions and notices](../THIRD_PARTY_NOTICES.md) and
[missing materials](../examples/reproduction/missing-materials.json).

## Match the archived experiment variant

Find the full commit and hashes under `models.<key>.tasks.<task>.checkpoint`
in [model-lineage.json](../examples/reproduction/model-lineage.json).
[SOURCE_PINS](../src/robotactile/model_support/assets/io.py) lists the source
revisions for ACT, FTP-1, N0-VTLA and optional Dream-Tac. Compare
`model_code_commit`, the SHA-256 of the weight file (`checkpoint_sha256`)
and the recorded companion file hashes. A missing or mismatched file leaves
that task unreproduced. Keep alternative checkpoints in a separate run.

| Model key and source commit | Required assets | Weight source recorded for the snapshot |
|---|---|---|
| N0-TWAM · `n0_twam` · `c43a2160` | Shared eight-task checkpoint, serving bundle, config, normalizer and prompt manifest | SHA-256 recorded. Filename, public repository and revision unknown. |
| UniVTAC ACT · `act` · `05bcd3ed` | Eight task-specific `policy_last.ckpt` files, configs, stats and shared encoder. Keep StrictACT `policy_best` separate. | Public repository and revision unknown. |
| FTP-1 · `ftp1` · `89fa681d` | Six task-specific step 19999 checkpoints, HPT assets, configs and normalization files. Use runtime ID `ftp1_policy`. Excludes `grasp_classify` and `insert_HDMI`. | `MJJJJ1064/ftp1_univtac_finetune` at `620ac69b4fffd2341300cfef1b1d224d56710ed3`. Weight terms unspecified in the record. |
| N0-VTLA mixed8 · `n0_vtla` · `03a0ce4d` | Locally trained `train759` step 160000 `model.safetensors`, normalizer, training config and serving bundle | Public training location and weight revision unknown. Official and initialization weights are different models. |

Dream-Tac (`dream_tac`, `14bab51d`) is an optional adapter outside the four
paper models. Its checkpoint tree, stats and experiment config are user
supplied and unverified. See the [file-level notice](../THIRD_PARTY_NOTICES.md).

## Prepare the execution environment

1. Supply the pinned UniVTAC tasks, robot and scene assets. Record Linux,
   GPU, driver, CUDA, Isaac Sim, Isaac Lab, cuRobo and model environment
   versions separately. The repository lockfile covers only part of this stack.
2. Configure local paths in each model manifest and integration config.
   Keep credentials outside the checkout. Node `runtime.json` accepts only
   `python`, `pythonpath`, `environment` and `working_directory`.
3. Supply trusted task requests, Clean rest references, spatial calibration,
   normalization pins and the frozen cohort. Follow the
   [deployment example](../examples/deployment/README.md) for queue and fleet
   inputs. The public records lack a complete execution bundle and a mapping
   from every accepted group to its worker archive. Record Git commits and
   source archive digests separately.

## 外部环境与资产

本源码候选提供适配、协议与执行代码；没有随包提供完整模型权重、生产 batch 输入包，
也没有通用的一键 Isaac／模型环境安装器。以下资产需按对应冻结合同独立准备。
本页依据当前源码接口整理，未联网核验下载可用性，也未执行模型加载或运行验收。

## 必需输入与路径

| 资产 | 需要交接的内容 | 显式配置位置 |
|---|---|---|
| 本项目源码 | Git SHA、本地补丁（若有）、实际 source archive hash | batch `manifest.json:source_sha256` 是 archive hash，不是 Git SHA |
| UniVTAC 与任务 | 固定 upstream revision、task 源码、机器人／场景资产 | request 的 `upstream_root`、`runtime_dir`；冻结 task registry 与 request |
| 模拟环境 | Linux、Isaac／IsaacLab、cuRobo、驱动／CUDA／GPU 与 Python 版本 | 节点 `runtime.json` 的 `python`、`pythonpath`、`environment`、`working_directory` |
| 模型源码与环境 | 模型 checkout、revision、独立解释器与依赖 | component options、integration config 和 artifact manifest |
| checkpoint 配套文件 | 权重、原生配置、normalizer／dataset stats、encoder、prompt、serving metadata 与 hashes | 各模型 manifest 的真实绝对路径及 digest |
| 触觉输入证据 | 同 task 的录制输入、Clean rest reference、spatial calibration 与 normalization pin | `tasks/<task>/control/seed-<template-seed>/request.json`、`tasks/<task>/control/rest-reference.json` 及冻结合同 |
| 批次与节点配置 | 完整 queue／fleet 模板、每节点 runtime／environment、model identity、cohort 与 seeds | 准备器显式参数，见 [部署准备](../examples/deployment/README.md) |

`PythonRuntime` 只接受表中的四个 runtime 字段，模型配置不能塞入该对象。
本地安装不会替远端或独立模型服务环境安装依赖；`deploy` 仅传输声明中列出的文件。
SSH 路由和 token 保存在外部配置，不随公开源码或复现材料分发。

## 模型身份与资源

源码 pin 的权威位置是
[assets/io.py](../src/robotactile/model_support/assets/io.py) 与各模型 manifest；
不能用 upstream 最新版本替代。以下列出接口需求，不承诺权重目前可下载或许可再分发。

| 路径 | 外部资源与约束 |
|---|---|
| N0-TWAM `n0_twam` | 外部源码与 serving bundle；component options 指定 `source_root`、`integration_config`、`model_root`、`n0_python`；`model_root` 匹配 manifest 的 `bundle_root` |
| ACT `act` | UniVTAC checkout；每 task/profile 的 checkpoint、stats、integration config 与 manifest，以及共享 encoder。官方 `policy_last.ckpt` 与历史 StrictACT `policy_best` 身份分开 |
| FTP-1 `ftp1` | `ftp1-policy` checkout、task-specific checkpoint、完整服务资源与输入／动作配置；权重许可状态及依赖条款按 notices 和上游说明处理 |
| N0-VTLA `n0_vtla` | N0-VTLA checkout、任务对应 serving bundle、官方 ZMQ 接口与 manifest；官方适配任务范围由其合同限定 |
| 可选 Dream-Tac `dream_tac` | Dream-Tac checkout、用户提供的 checkpoint tree、stats、实验配置与服务环境；合同标记 `user_supplied_unverified`，不是本次四模型已评测声明 |

N0-VTLA **mixed8** 是本地自训最终权重的独立实验身份，仍使用模型名 `n0_vtla`，
不是单独 registry key。其八任务授权与官方适配的任务范围不同；必须交接实际训练配置、
checkpoint、对应执行源码和 manifest，不能将本地权重标成官方发布，也不能合并结果归属。
当前源码包不携带 mixed8 权重或其私有生产批次。

N0-TWAM integration config 使用 `integration_id=n0_twam` 与
`transport=official_websocket`；其他模型使用各自 schema。
参数接口可通过 `native_config_schema(name)` 查看，运行资源通过
`native_registry(resources, ...)` 显式注入。

## 批次路径与缺口

准备时显式传入 `--contract`、`--remote-outputs`、`--remote-source-root` 和
`--remote-state-root`；后三项必须为规范的绝对 POSIX 路径。输入模板、证据目录、
模型身份和 normalization pin 的完整调用见 [部署准备](../examples/deployment/README.md)。
response-v2 的 N0 路径还需显式指定 `--normalization-revision uint8_fixed_255_v1`
及匹配的 `--normalization-source`，见 [归一化说明](n0-input-normalization.md)。

新正式实验沿用 [v5-response-v2 / S5 / index-1 基准](noise-baseline.md)。缺少模型支持、
task-bound reference、批准频率派生或原始配置时应记录缺口；不能换任务、改剂量、
重抽 seeds 或降低证据门槛补齐。历史 worker 和结果继续使用原冻结身份。

对外复现仍需独立交接完整可共享环境记录、权重与输入包；源码本身不补齐这些资产。
完整顺序见 [复现部署](reproducible-deployment.md)，来源及分发限制见
[provenance.md](provenance.md) 与 [THIRD_PARTY_NOTICES.md](../THIRD_PARTY_NOTICES.md)。
