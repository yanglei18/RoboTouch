# 同行复现：从源码到独立 execution

本流程描述当前源码接口，供未来获得实验授权后使用；本文编写时未运行测试、构建、
部署、模型加载或实验。现有批次不迁移，不替换其源码、服务或工件。
所有新准备、传输和执行使用代码树外的独立目录与 execution lineage。

## 1. 固定源码与外部环境

从维护者提供的仓库地址取得明确的 commit，在独立 checkout 中使用该 SHA：

```sh
git clone "${SOURCE_URL:?set the source repository URL}" "${SOURCE_DIR:?set a new checkout path}"
git -C "$SOURCE_DIR" checkout --detach "${SOURCE_COMMIT:?set the exact commit SHA}"
cd "$SOURCE_DIR"
git rev-parse HEAD
python3 -m venv "${LOCAL_ENV:?set a new environment path outside the checkout}"
"$LOCAL_ENV/bin/python" -m pip install -e '.[gpu,zmq,preview]'
export PATH="$LOCAL_ENV/bin:$PATH"
```

`pyproject.toml` 声明 Python >=3.10、NumPy 和 typing-extensions；`gpu` 提供 NVML
绑定，`zmq` 提供传输依赖，`preview` 提供输入预览依赖。这里的安装命令使用声明的
版本范围，不声称获得与作者相同的完整环境。仓库另有 `uv.lock`，但外部原生 runtime
不由本包或该锁文件安装。远端应使用各节点配置指定的 Python 和原生环境，不能以
本地虚拟环境代替 Isaac／模型运行环境。

复现交接需提供：Git SHA（若包含本地补丁同时保存补丁）、实际 Python／依赖版本、
OS／驱动／CUDA／GPU 身份、外部模型及 UniVTAC 等源码 revision、Isaac／cuRobo
版本、checkpoint 与原生配置 hash、task assets、task-bound reference／calibration。
这些环境版本、模型权重和完整生产输入并未随源码提供；缺失时不能宣称完整复现。
外部资产需按其许可证另行获取，私有 SSH 路由、identity 和 token 不进入 Git。

准备器保存的 `manifest.json:source_sha256` 是 `source.tar.gz` 的 SHA256，
不是 Git commit。它快照所选源码文件的当前字节；Git SHA 和 archive hash 都应留存，
不能用版本号 `0.1.0a3` 单独确定实际执行源码。

### 外部依赖的准备顺序

完成上述包安装后，按以下顺序准备目标节点。这里说明交接与配置步骤，不提供未经
固定版本约束的通用 Isaac／模型安装命令；具体安装方法应取自选定 upstream revision
的说明及实验维护者交接的环境记录。

1. 取得冻结 request、模型 integration config／artifact manifest、task registry 与
   对应源码 pin。在代码树外准备 UniVTAC 和所选模型的 checkout，使用指定 revision。
   UniVTAC factory 会核对 commit、工作树状态和任务源码；不能用“最新版”替代。
2. 按 artifact manifest 准备权重、原生模型配置、normalizer、prompt 和 serving
   metadata，保留其目录结构及文件 hash。下载 checkpoint 并不自动生成完整 serving
   bundle；`model_support/assets/` 与 `n0_assets.py` 消费各自模型的合同，不能通用互换。
3. 准备选定任务需要的机器人／场景资产及外部配置；按原 request 保留 task、action、
   reset、success 和频率约束。另行准备同 task 的录制输入、rest reference 与 calibration，
   在下一节用于冻结 batch。仓库的 task registry 不能替代这些实际资产。
4. 在目标 Linux 节点按冻结版本准备 Isaac／IsaacLab、cuRobo 及其驱动和运行依赖。
   当前 UniVTAC 原生入口要求 Linux 且能定位 `isaaclab.app`；这只是启动前置条件，
   不代表任务资产或 GPU runtime 已可用。模型服务使用该模型的独立 Python 环境；
   Isaac 的 Python 不应被默认当作 N0 等模型服务的解释器。
5. 将已准备的真实路径和环境写入新批次所使用的 runtime、request 与 integration 配置，
   再执行下一节的批次准备。跨进程应保证项目包／声明的源码路径可导入；本地的
   `pip install -e` 不会替远端或独立模型环境安装本项目。外部文件不会因 `deploy`
   自动获得，只有 deployment 声明中列出的文件会被传输。

下表列出配置交接时需要明确的字段位置；模型专属参数仍以对应源码合同为准。
这里的“需明确”包含为可复现性显式选择的字段，并不意味着每个字段都没有代码默认值。

| 配置位置 | 必须明确的内容 |
|---|---|
| 节点 `runtime.json` | `python` 为目标解释器绝对路径；`pythonpath`、`environment`、`working_directory` 按该节点环境填写。`PythonRuntime` 仅接受这四个字段，不能在其中塞入模型配置 |
| 冻结 UniVTAC request | `upstream_root`、`runtime_dir`、`simulator_device`、`launcher_args`；以及原 task、policy、seed、action／episode 限制与 reference 路径。使用匹配版本的完整 request，不能仅凭本表构造替代 request |
| 部署 component options | 保留原 factory；`request` 与 `request_sha256` 绑定真实文件，`action_execution_contract` 保持冻结值；其他选项按对应 factory 填写 |
| N0-TWAM component options | `source_root`、`integration_config`、`model_root`、`n0_python`、`server_startup_s`；`model_root` 必须匹配 manifest 的 `bundle_root`。normalization 的 revision/source pin 见下一节 |
| N0-TWAM integration config | `schema_version=robotactile-model-integration-config-v1`、`integration_id=n0_twam`、`artifact_manifest`、`device`、`transport=official_websocket`；artifact manifest 的 source revision、路径和 hash 必须对应实际 serving 文件 |
| ACT / UniVTAC | 每个 task 与 profile 使用对应的 checkpoint、dataset stats、integration config 和 artifact manifest，另有共享 encoder；不是一个多任务权重。显式固定 `policy_kind=act`、设备、action contract 和 episode 限制 |
| 其他模型 | 使用该模型 `model_support/assets/` 与 factory 的字段，不套用 N0-TWAM 的 schema；原生 policy 参数可通过 `native_config_schema(name)` 获取 |
| 节点 `environment.json` 与 fleet | 保留匹配模板的格式；填入实际节点路径、设备、路由和必要环境值。私有凭据保存在外部配置，不写入源码或公开复现包 |

缺少 upstream revision、完整 bundle、task assets 或原生环境记录时，应在交接中明确
缺失项。准备器不能推导这些输入，也不能通过更换模型、任务或合同来补齐。

## 2. 准备冻结 batch

先取得与目标协议匹配的完整模板和输入证据；脚本不是任意任务的通用生成器。
模板须有 `queue.json`、匹配 fleet、每节点 `runtime.json`／`environment.json`，
每个 context 恰含一个且不重复的 task。输入目录需要
`tasks/<task>/control/seed-<template-seed>/request.json` 和
`tasks/<task>/control/rest-reference.json`。模型身份 JSON 按 task 索引，包含原始
`task_id`、`checkpoint_sha256`、`config_sha256`；它们必须与模板 request 匹配。
准备器还读取模板的 F1/F3/F6 manifest 等字段；只有字段齐备且语义匹配的模板可用。

设置 [准备命令](../examples/deployment/README.md#可移植的批次准备) 中全部变量并执行
该命令。`NEW_BATCH` 必须尚不存在，其父目录需已存在；远端三个根路径必须是绝对
POSIX 路径。`SEED_START`、`TEST_ROLLOUTS`、contract 和 normalization 必须来自
已选定协议，不能为了让脚本通过而修改科学配置。固定协议无法由此准备器表示时应报告
缺项，不能替换 onset、dose、template、condition 或 cohort。

### ACT 的采样频率与 episode 限制

ACT 120Hz 派生需显式使用 [二次开发说明](development.md#act-的显式120hz派生) 中的
版本标记，从60Hz冻结参数保持物理时长地换算。这个 kernel 接口不会自动替完整批次
准备器选择 ACT、构造模型身份或改变 request；模型切换仍需匹配的完整模板与外部资产。
当前源码没有随包提供私有生产批次的 ACT 启动脚本或 task-bound 输入包。

在冻结新 protocol 前，对齐 request 与 `EpisodeLimits`：
`max_queries = max_observation_steps - 1`，`max_actions = max_control_cycles`；
invalid-action 与 action-rejection 策略也必须相符。当前 ACT 集成将 request 的
`wall_timeout_s` 作为评分边界，因此 protocol 的 `scoring_wall_timeout_s` 必须
记录相同值。7200秒是已授权批次的一项选择，不是所有 ACT 模型的通用常量。
不能直接复制 N0 的 infrastructure-only wall-time 合同；也不能绕过 runner 的一致性检查。

采样网格换算与任务预算分别冻结。原生任务提前终止时只消费 noise 计划前缀，不能为了
覆盖完整窗口擅自扩大动作预算。已有 manifest／queue 一旦冻结，修正需要独立 lineage、
保留原工件及对应授权，不覆盖历史记录。

`--normalization-source` 为 `{path, sha256, base_sha256}` JSON pin；fixed255
合同要求此输入。response-v2（`optical_raw_response_v2`）还必须显式传入
`--normalization-revision uint8_fixed_255_v1`，不能只提供 source pin；其他合同沿用
其冻结 revision。它指向已独立准备的原生文件，准备器不会安装或改写该文件。
可选 `--template-fleet` 指定匹配 queue 的 fleet；`--proxy-jump` 和可重复
`--proxy-jump-exclude-node` 显式指定路由。模板继承的解释器、模型路径与硬件描述
必须适用于目标环境，不能把模板的私有配置当作便携默认值。

产物包括 `manifest.json`、`queue.json`、`fleet.json`、`noise-contract.json`、
`deployment.json`、`source.tar.gz`、`tasks/`、`nodes/`、`transfer/` 和
`control/node-tokens.json`。准备阶段不连接 SSH、不启动实验、不导入历史 accepted。
整个目录含私有配置和 token，不应公开上传；对外共享应单独准备不含凭据的交接材料。

## 3. 本地 check-only、传输与 launch

当前 `deploy` 没有 `--check-only` 参数。以下现有 Python API 是仅本地解析声明、
核对本地文件 pin／目标结构的路径，准备器也会调用它；不执行 SSH，不检查远端环境，
不输出含 token 的 payload。无需对刚成功准备且未改变的输入重复执行。

```sh
python - "$NEW_BATCH/deployment.json" <<'PY'
import sys
from pathlib import Path
from robotactile.deployment import prepare_deployment

_, prepared = prepare_deployment(Path(sys.argv[1]))
print({"local_deployment_declaration": "valid", "nodes": len(prepared), "launches": 0})
PY
```

这不证明远端文件、SSH、GPU、权重或模型兼容。确认输入和授权后，传输声明的文件：

```sh
python -m robotactile.cli deploy \
  --config "$NEW_BATCH/deployment.json" \
  --output "$NEW_BATCH/deployment-receipt.json"
```

`deploy` 会连接远端并写文件；不安装外部环境，也不启动 worker。receipt 路径必须是
新的，不能覆盖旧 receipt。启动使用同一批次与准备时的固定端口：

```sh
python -m robotactile.cli batch-serve \
  --plan "$NEW_BATCH/queue.json" \
  --fleet "$NEW_BATCH/fleet.json" \
  --state "$NEW_BATCH/control/batch-state" \
  --tokens "$NEW_BATCH/control/node-tokens.json" \
  --port "${BATCH_PORT:?use the frozen coordinator port}" \
  --fleet-status "$NEW_BATCH/control/batch-state/fleet-status.json" \
  --max-restarts "${CONTROL_RESTART_LIMIT:?set the approved control restart limit}"
```

`batch-serve` 调用本身就是 launch，没有额外 `--launch` 开关。它启动 coordinator
与 fleet，可能进一步启动 GPU worker，应仅运行获准的唯一实例。控制进程 restart
limit 不等于实验 attempt/retry limit。上例是无 recovery 配置的新批次；若获准计划已有
`--recovery-config` 或 `--historical-source`，应按原方案显式传入，不自行增删或制造
重试授权。现有运行批次继续原执行版本，不照此重启或迁移。

## 4. 只读监控与结果重现

上述 `batch-serve` 将当前 fleet 路径和 fleet／queue 内容 hash 写入标准
`control/batch-state/batch-service-status.json`。该状态产生后，在独立终端运行：

```sh
python -m robotactile.cli gpu-collect --batch "$NEW_BATCH" --interval 30
```

collector 的 `active_fleet()` 优先读取标准服务状态中的 `fleet_path`，校验 schema、
fleet／queue hash、batch 内绝对非 symlink 路径及节点身份。只有缺少该新字段的旧版
状态才回退读取既有 `control/launch-receipt.json` 的 `command`／`fleet_sha256`。
新流程无需手填 receipt；不要为监控伪造执行记录，也不要迁移现有运行批次。

collector 使用最近声明的 fleet 身份，不要求该控制服务当前存活或状态时间戳新鲜；
新鲜 GPU telemetry 仍不能证明控制服务健康。`ExistingFleetChannels` 是另一个运维
维护 API，仍要求旧 launch receipt 的真实 PID 和完整命令以验证进程所有权，不能将
collector 的状态读取路径当作该维护 API 的授权或替代身份。

collector 以独立 SSH 通道只读远端 NVML，但会写本地 telemetry 和 singleton lock；不能
与同 batch 的已有 collector 重复运行。dashboard 的配置格式和启动命令见
[监控说明](monitoring.md)。准备器不生成 dashboard bridge/service 配置，需按实际
coordinator 状态路径另行提供。监控不会授权重试或修改 accepted；占卡、API 可用和
进程存活均不证明 rollout 完成，过期或缺失样本必须保留 unknown/stale 状态。

中央位于服务器时，服务器 ledger 是唯一写入端；本地使用
`remote_snapshot_command` 拉取只读摘要，不复制出第二个可写 ledger。
显式 `--fleet` 可为 GPU collector 指定该 batch 内的只读 fleet 镜像；节点集合仍需是
原 queue 的非空子集。远端拉取间隔和进度过期阈值需覆盖正常传输耗时，配置字段及
默认值见 [监控说明](monitoring.md#remote-central-coordinator-json-only-local-mirror)。

若已有原始 node plan 和匹配 ledger，可离线提取 accepted 记录，再汇总快照：

```sh
python -m robotactile.cli batch-snapshot \
  --plan "${NODE_PLAN:?set the original supported batch plan}" \
  --ledger "${LEDGER_PATH:?set its matching ledger}" \
  --output "${SNAPSHOT_OUT:?set a new external snapshot file}"
python -m robotactile.cli batch-summary --source "$SNAPSHOT_OUT"
```

`batch-snapshot` 的 plan 应采用其支持的原始 batch-plan 格式，不能拿 queue-node
控制 envelope 冒充。多个节点用多个 `--source`；summary 是 accepted-only 的已记录
指标，不执行科学复验。若要重算符合科学 evidence tier 的结果，提供原冻结 protocol、
明确选定的完整 publication 与可信 validator：

```sh
python -m robotactile.cli score \
  --protocol "${PROTOCOL_PATH:?set the original frozen protocol}" \
  --publication "${PUBLICATION_PATH:?set the original publication}" \
  --validator "${VALIDATOR_SPEC:?set the trusted module:callable}" \
  --validator-sha256 "${VALIDATOR_SHA256:?set the frozen validator pin}"
```

按原结果选择规则重复 `--publication` 纳入各组；不得选择最好 attempt 或拼接条件。
validator 必须来自可信源码及原 pin，不能接受结果包自带的任意可执行入口。报告需保留
coverage、缺失／不合格组、配对分母和原 cohort；`score` 拒绝 engineering smoke。
如需 `replay-outcome`，它仅支持指定 lift-bottle 规则的离线回放，不是新的 closed-loop
实验。完全重跑仍需要原冻结资产、外部环境和新的 execution 授权，不覆盖历史结果。

## 当前可交付范围

源码提供准备、传输、控制与读取工件接口，但未提供通用的一键生产环境安装器、完整
公开模板／输入证据包或所有模型 checkpoint。实际复现所需的这些资产及其版本尚需由
实验维护者交接。本文接口说明不代表当前环境的运行验收记录；服务状态中的 fleet
声明到 collector 的路径也未在本轮实际运行验证。
扩展入口见 [二次开发](development.md)，运行隔离规则见 [控制生命周期](control-lifecycle.md)。
