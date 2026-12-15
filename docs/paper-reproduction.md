# 四模型 v5-response-v2 历史实验材料

**RobTouch 复现范围**　可从已验收的逐条件计数重建四组历史快照。论文主表来源尚未对齐，
不能将本页的汇总称为主表复现。详见 [指标计算和缺口](snapshot-metrics.md)。

整理日期：2026-11-15。本材料来自既有冻结文件和汇总记录；没有新增实验、测试、
审计、部署或科学配置变更。材料整理时源码是未提交的 developer-alpha 候选；
后续提交版本以 Git 为准，`source-state.json` 保留整理阶段的来源基准。

## 交付范围

| 模型 / 命令选择项 | 原始 cohort | 本材料采用的 accepted 快照 | 权重身份 |
|---|---:|---:|---|
| N0-TWAM / `n0_twam` | 8任务 × 100 seeds = 800组 | 790/800 | N0-TWAM serving bundle；任务配置分别固定 |
| ACT / `act` | 8 × 100 = 800组 | 793/800 | 官方 UniVTAC，各任务 `policy_last.ckpt` |
| FTP-1 / `ftp1` | 6 × 100 = 600组 | 527/600 | 官方 task-specific FTP-1，step19999 |
| N0-VTLA mixed8 / `n0_vtla` | 8 × 20 = 160组 | 135/160 | 自训 mixed8 / train759，step160000 |

每组包含同 task/seed 的 Clean + 14 fault 条件，不是单个 rollout。
四模型快照并非同一时刻，日期和分母见 [实测结果说明](reproduction-results.md)。
FTP-1不包含 `grasp_classify`、`insert_HDMI`；不得用补零方式扩充成八任务宏平均。
VTLA的20 seeds是冻结100 seeds的前20个，不能直接与另外三个模型的全部100 seeds
当作逐seed配对对比。重新做严格配对统计需要对应seed级记录，当前任务未重新计算。

## 文件与对应关系

| 材料 | 内容 |
|---|---|
| [model-lineage.json](../examples/reproduction/model-lineage.json) | 四模型各任务的checkpoint/config/stats hash、上游code/revision、已知执行源码版本、原protocol及证据路径 |
| [模型版本表](paper-model-versions.md) | 人可读的任务权重表及多版本执行记录 |
| [frozen/](../examples/reproduction/frozen) | 30个task的原始科学字段摘录：完整noise manifests、seeds、condition order、reset pairing、rest hash、验收门槛 |
| [results/](../examples/reproduction/results) | 450条实测条件汇总、32行八任务展示矩阵、模型宏/微平均及来源hash |
| [missing-materials.json](../examples/reproduction/missing-materials.json) | 未交付资产、许可证与证据缺口 |
| [source-state.json](../examples/reproduction/source-state.json) | 本地源码基准commit及未提交状态；不冒充历史运行源码 |
| [paper_reproduce.py](../scripts/paper_reproduce.py) | stdlib离线表格导出、身份读取和对既有batch-serve的薄入口 |

来源路径是作者归档树相对路径，用于定位证据，不是公共下载地址。
`known_sources`记录的是已找到的历史版本，不能推断每个accepted组都使用了最终版本。
Git commit、源码archive SHA256、模型checkpoint SHA256、protocol文件SHA256和
protocol canonical-content SHA256是不同身份，不能互换。

`frozen/*.json` 是科学字段的逐值摘录，明确排除了依赖私有路径的 `component_cases`。
摘录保留原protocol文件/内容hash，但自身不是原protocol，也不能直接作为launch输入。
没有覆盖、重写或重新冻结任何历史文件。原protocol、request、factory pin和完整资产
仍由独立执行包提供。

## 冻结扰动与采样

共同基准为 `v5-response-v2 / S5 / start_index=1`，源合同文件SHA256：
`e2b0346fff4a8f1b5b49d164438ed18e9e3308df39356ed209dac0d57a11ec2c`。

- N0-TWAM：沿用N0冻结60Hz noise manifests。
- ACT：沿用已批准的 `physical_60_to_120hz_v1` 派生。
- FTP-1：直接使用ACT冻结120Hz manifests，不再次换算。
- N0-VTLA mixed8：10Hz动作、60Hz独立触觉采样、120Hz仿真；沿用批准的前20-seed
  cohort和N0的60Hz扰动。不能将60Hz噪声直接改为10Hz。

保留每个task的rest/spatial calibration、operator seeds、具体动态参数、窗口、
condition order与验收规则。统一扰动定义不意味着不同模型的接触轨迹、实际曝光量、
动作频率或任务成功率相同。统计中不能以截图观感替代输入证据。

所有30个已记录task protocol的 `evidence_tier` 都是 **`engineering`**。
这些结果来自已有仿真评测汇总；本材料没有将该字段升级为 `live`，也不将ledger
accepted称为额外独立的live科学资格验收。`score` 对证据等级有自己的限制，不能为
让命令通过而改tier或绕过validator。

## 离线重算历史快照（无需 GPU）

从仓库根目录执行，使用Python 3.10+；不需要安装Isaac、Torch或项目包：

```sh
python3 -B scripts/paper_reproduce.py tables \
  --model all --output ../robotactile-paper-tables
```

输出五个 CSV、`RESULTS.md`、来源说明和输入输出哈希。已有输出目录不会被覆盖。
入口读取原始长表的 `successes` 和 `n`，重新构造任务矩阵、模型汇总、相对下降率及任务来源表。
归档里的短表只保留作历史记录。输出中 `source-provenance.json` 的哈希描述原始文件，
`export.json` 描述本次派生文件，二者不能混用。
可将`all`替换为`n0_twam`、`act`、`ftp1`或`n0_vtla`分别导出。
这只重现现有汇总表，不重新判断成功，不重算已删除的原始轨迹，也不生成新的accepted。

读取单个模型的权重、配置、源码和缺失项：

```sh
python3 -B scripts/paper_reproduce.py describe --model n0_vtla
```

`sr_pct`为既有实测比例，`n`为该task/condition的accepted分母。
未accepted不计零；noise macro先平均14条件，再对支持任务等权平均。
论文Clean映射的推算值、裁剪下降率及指定Lift Bottle 73%均不混入这些表。

## 重新开展GPU评测的入口（完整外部执行包就绪后）

本仓库没有公开可直接下载的完整生产执行包，因而**不宣称clone后即可重跑全部结果**。
先按 [外部资产](external-assets.md) 和 [部署流程](reproducible-deployment.md)
准备权重、normalizer、encoder、task资产、rest/calibration及原生环境。
权重必须与本材料中对应task的hash相符；下载地址未确认时明确缺失，不取“最新版”代替。
实际运行使用的代码和环境需另行固定；使用当前整理源码是新的execution，不等于原历史
运行的逐字节重现。

完整执行包应由可信准备流程产生，包含匹配的`queue.json`、`fleet.json`、每task
完整protocol/request、模型integration配置、runtime、固定source/factory/validator、
retry policy及外部node-token文件。必须是新的完整cohort，不使用原来只含547待执行组的
FTP续跑队列替代600组。原厂生产queue中的路径不能不经处理直接搬到他人机器。
生产凭据、SSH路由和node tokens不随开源包分发。

此入口不生成新protocol、不改路径、不授予重试、不传输文件；环境和声明文件部署就绪
后才可使用。下列变量必须由该独立执行包明确给出，不能填作者生产目录：

```sh
export MODEL=n0_vtla
export BATCH=/data/reproduction/n0-vtla-mixed8
export TOKENS=/data/reproduction/private/node-tokens.json
export STATE=/data/reproduction/n0-vtla-mixed8/control/batch-state
export PORT=8780
export CONTROL_RESTART_LIMIT=8

python3 -B scripts/paper_reproduce.py launch \
  --model "$MODEL" --batch "$BATCH" --tokens "$TOKENS" \
  --state "$STATE" --port "$PORT" --max-restarts "$CONTROL_RESTART_LIMIT"
```

路径、端口和控制进程restart limit是独立环境示例，不是实验attempt上限。
上述调用默认只输出batch-serve命令；它比较完整cohort和已记录科学字段，**没有验证
外部权重文件、环境、组件源码或运行健康**。实际执行由现有框架继续核对组件绑定与验收。
需要真正启动这个新的评测时，在同一命令末尾显式增加`--execute`。
`--state`已有内容时入口拒绝启动，恢复旧服务应使用既有服务流程。

选择项统一为`ftp1`，原FTP protocol中的模型ID仍保持`ftp1_policy`，不会重写。
不得通过更换校准、缩短窗口、降低门槛、重跑已accepted或跨attempt拼接来补结果。
本次整理没有执行launch分支，也没有宣称其已通过新环境运行验证。

## 当前缺口与原始证据可用性

1. **未公开完整执行资产包**：权重实体、任务资产、normalizer/encoder、rest和环境
   镜像没有随源码发布。已有部分hash与来源，不等于这些文件已可从公共渠道获取。
2. **历史版本对应不完全**：已找到若干worker/control archive及model code pins；
   不能凭当前HEAD或最终worker SHA补写所有accepted组的运行版本。
3. **完整环境锁缺失**：包内`uv.lock`不包含全部外部Isaac/CUDA/driver/model运行环境；
   完整版本清单和可分发安装资产仍需交接。
4. **原始工件删除**：2026-11-15按用户明确授权删除了A800表列24批次63个工件目录，
   涉及accepted原始输出及唯一失败证据。当前保留的汇总、协议、ledger记录或H800
   部分工件不能被描述为完整原始证据备份；本包不能重新产生已删除的逐帧证据。
5. **权重许可未完成交接**：FTP记录`upstream_unspecified`及Gemma相关条款；其他
   权重也不能因知道hash而默认获准再分发。没有把项目代码许可证延伸到外部权重。

这些缺口已逐项写入机器可读清单。现有材料支持结果表重现、参数对照与源码复用；
完整closed-loop复现仍依赖缺失资产的补齐及后续明确授权的环境验证。
材料整理没有发布代码，Git分支交付按后续独立授权进行。
