# 控制生命周期与隔离边界

本页汇集原 README 的控制层语义，供维护与部署时查阅。部署命令见
[统一入口](deployment-entrypoints.md)，只读展示与采集见 [监控说明](monitoring.md)。
描述代码机制不代表对应运行批次已采用新代码；实际行为需绑定该批次冻结工件与执行版本。
控制主流程来源于 `63f431253b10e52e` 的历史恢复，并保留单节点、唯一写入端和
后续已存在的兼容修正；当前整个工作树不是原始63f归档。2026-10-19 本轮仅收拢并
提交已有源码与文档，未运行测试、部署或启动实验；身份及历史边界见
[控制层基线说明](control-baseline-63f.md)。

## 开发时从哪里修改

| 文件 | 单一职责 |
|---|---|
| `controller.py` | 历史逐 lane 编排、本地监督、publication、状态投影与退出流程 |
| `controller_status.py` | coordinator 保留的终态报告兼容规则 |
| `supervisor.py` / `guardian.py` | 设备与 execution 生命周期／实际子进程生命周期 |
| `publisher.py` / `artifacts.py` | 既有 publication 流程／快照存储与容量计账 |
| `coordinator.py` / `ledger.py` | 中央串行写入边界、节点 RPC 视图／持久化结果状态 |

`BatchController` 继续拥有全部组件及关闭顺序。本地监督 `_LocalSupervision` 和状态
投影恢复到 `controller.py` 内；现存 `controller_publication.py`、
`controller_reporting.py`、`controller_supervision.py` 保留供旧调用者读取，但不再是
恢复后 controller 的执行路径。不要把它们叠加回主循环。本地修改不热更新远端进程。

### Publication 与并发恢复的修改入口

`BatchController._publications()` 沿历史路径消费 Publisher 结果，并以原 binding
提交或继续发布；恢复不新增调度层、队列或数据库。

| 要修改的行为 | 入口 | 保留的边界 |
|---|---|---|
| 选择与 claim | `QueueLedger.next_job()` / `Coordinator.call()` | 逐 lane 选择；accepted 排除和原重试门仍由中央 ledger 决定 |
| 异步 RPC 完成 | `BatchController._finish_rpc()` | 沿原 owner/binding 接续，不凭超时创建另一 attempt |
| publication 准备 | `BatchController._prepare_publications()` | verified cleanup 后转换原 reservation；缓冲满仍有界等待 |
| publication 提交与 ACK | `BatchController._start_publication_calls()` / `_finish_publication_calls()` | 保持原写入顺序、错误和原 binding |
| 终态存储释放 | `BatchController._release_publication()` | 只按中央真实终态将留存工件标记 archived，不删除结果 |

提交 ACK 的恢复仍以 ledger 的真实终态为准。QueueLedger 与 controller 同时恢复为
历史 Future → calls 接口，关闭时等待原有 pending Future；不混用后续批量 RPC、
批量 selection 或 ACK 快速推进实现。

这些带下划线的方法是维护入口，不是供第三方直接调用的稳定 SDK。对接模型、任务或
模拟器优先使用 [二次开发接口](development.md)；改控制层时继续从现有 `call()`、
controller 主循环和统一部署入口进入，不直接绕过其节点校验、锁或验收边界。
恢复不赋予额外重试权限，也不改变 worker timeout、实验预算或验收规则。

## Worker 期限与本地监督

新建 supervisor execution 使用 `progress_origin=launch_v1`：首次 executor launch
前将 progress 起点与一次性 launch intent 一起持久化，准备／排队时间不消耗 worker
的无进展期限。launch 确认耗时不会续期；重启、重复 launch 或丢失确认也不重置起点。
绝对 runtime 仍从 prepare 起算。缺少该标记的历史 execution 保持原有期限，不原地迁移。
此变更不授权重跑失败组；重试仍需满足现有 ledger、cleanup 和精确授权检查。

运行中每个 GPU lane 的本地监督独立于中央 RPC；读取进度异常时仍执行原有
deadline/cleanup 检查，不续期、不跳过 owner 校验。高频路径只读当前 execution，
完整历史仍可显式读取。状态中的 `node.local_supervision`、`control_transport` 与
`publication` 分别说明本地消费进度、通信和待验收容量；它们不是 task success。
历史没有记录的 RPC 方法或错误不能事后推断为确定根因。

## 执行槽、publication 与恢复

执行槽与 publication 缓冲分开计数：执行上限取该节点 GPU 数，既有
`max_pending_attempts` 限制待发布缓冲。verified cleanup 后，经同一幂等入口
把 reservation 从 execution 转入 publication。当前恢复版本在 publication 缓冲已满时
也会拒绝新的 execution 预留；已有 execution 在缓冲满时保留原有存储承诺，等待 promotion。
因此“分别计数”不表示 publication 没有补位反压。容量门允许后，由后续 controller tick
继续补位；恢复后的历史主流程不使用额外的事件唤醒路径。
磁盘字节预留仍保留到中央终态确认后才释放，工件不提前计为
accepted。缓冲满或真实磁盘不足时施加有界背压，不绕过资源隔离，也不保证物理故障时满载。
收到中央终态 ACK 后，完整历史包退出活跃 execution/publication 字节计账，
其原路径、内容和 accepted 行仍保留。`resident_bytes` 表示驻留总量，
`archived_bytes` 表示留存终态包，`used_bytes` 表示活跃工作占用；真实磁盘 free floor
仍包含历史包占用。只根据原 ledger 终态事实恢复计账，不用目录名或 GPU 占用推断完成。
publication 仍使用既有 Publisher 和同 binding 恢复路径，不重新 rollout；状态展示
copy/hash/validate 等阶段及最后真实进展，不用心跳假冒进度。恢复调度与 `recovery_blockers` 使用同一
判定逻辑，显示授权、重复失败、预算及证据门的阻因，不自动增加 attempt。
`terminal=true` 只表示没有可继续调度的工作；只有 `successful=true` 才表示
全部计划组已被工程验收。这些改进不新增调度服务或数据库 schema。

publication 的完整校验按条件依次执行：每个条件仍检查原始观测、输入与动作绑定、
noise evidence 和任务结果；跨条件 reset pairing 只保留所需的 `reset/context`，
避免整组原始观测同时驻留内存。刚解码且已核对的 observation hash 在同一次读取中复用，
不使用跨调用 hash 缓存；noise 校验路径只执行一次相同的 episode receipt gate，
最终 clean/delivered record、trace 和配对检查仍保留，不降低验收门槛。

Publisher 是常驻子进程，validator 在进程启动时加载，并非每次 publication 热加载。
本地优化不会自动作用于当前批次；启用新版需要独立版本的控制包与对应 validator 身份，
经授权在 publication 边界完成控制层切换，不能原地覆盖冻结源码或注入正在运行的进程。

运行节点由当前 fleet 的 `nodes` 决定，冻结 queue 仍保留全部历史节点和结果。
`batch-serve` 把同一 fleet 传给 `queue-serve --fleet`；直接使用 `queue-serve`
而不指定 fleet 时仍要求全部 queue 节点。退役节点不能领取新任务，但原 owner 的
监督、cleanup 和 publication 仍可完成。终态要求当前节点真实停止，并检查退役
节点的原 attempt 是否已经结束、保留的 cleanup receipt 是否匹配和 publication
是否完成；不把暂停标志当作清理证据。`lifecycle.active_nodes`、`retired_nodes` 和
`retired_unresolved_attempts` 明确展示判定范围，不伪造退役 controller 的停止状态。
fleet 正常返回终态时，服务不消耗崩溃重启预算；若中央生命周期证据仍不齐，
以 `queue_terminal_lifecycle_unverified` 停止；中央报告缺失、过期或未确认 terminal 时，
以 `fleet_terminal_queue_unconfirmed` 停止。缺少证据不被认定为 accepted 或 cleanup 成功，
也不通过重新启动同一 fleet 来补证据。

`batch-serve` 分开判断中央存活与状态投影新鲜度：只用同 queue hash 的
`GET /healthz` 确认 endpoint 身份，短超时探测并缓存；`status.json` 过期不会在
健康 endpoint 上触发关闭，终态仍须原有新鲜报告及 `terminal_verified` 证据。
endpoint 连续不可用超过 readiness 期限时，只恢复当前服务创建的 coordinator，
沿同一 state／ledger 和原 control restart 预算退避重启；保留 fleet、隧道及远端
worker。中央恢复预算耗尽或配置退出时，服务明确报 failed 并沿原关闭流程收尾；
显式停止服务也执行原关闭流程。该恢复不增加科学 attempt 或修改 accepted／retry 门。

## 节点 admission 暂停

中央 Coordinator 的节点运维暂停使用其 state root 下的 `operator-admission.json`，
须以当前用户拥有的 `0600` 普通文件原子替换写入（可用
`robotactile.artifacts.write_json(path, document, replace=True)`），不要原地覆盖。
文档格式为 `{"schema":"robotactile.operator-admission.v1","queue_sha256":"<content_hash(plan)>","paused_nodes":{"<node-id>":"<operator-reason>"}}`；
`queue_sha256` 必须绑定当前冻结 queue。开关只阻止指定节点的新 selection／首次 claim，
屏障前已经 claim 的有限尾部继续自然完成，包括可能尚未 launch 的任务；它不是 worker
立即停止命令，也不修改 protocol、retry、attempt 或 accepted 结果。坏文件只对新 admission
fail-closed，既有 owner 的监督与 publication 继续。暂停文件不会因批次进入 terminal
状态而被自动忽略；恢复须原子写入同 schema、同 queue hash、`"paused_nodes":{}`，
其他内容保持不变。`status` 与 `snapshot` 中的 `operator_admission` 展示当前状态。

## 单次额外恢复授权

精确的 `operator-recovery.json` grant 可选填 `next_attempt`，仅用于用户明确授权的
单组额外一次恢复。它必须等于该组非 revoked attempt 数加一，并仍绑定最新失败
attempt 的 ID、binding hash 和 failure code；只对这一次放行重复失败及总次数门，
不改全局 `max_attempts`。publication、cleanup、GPU health 和 accepted 排除门仍执行。
创建新 attempt 后旧 grant 不再匹配最新 binding，不能继续生成下一次重试。

## Guardian 与可选 graphics 隔离

Linux container guardian 可通过 executor state 根目录的私有 `graphics-profile.json`
显式开启 owner EGL 隔离；无文件时行为不变。格式为
`{"schema":"robotactile.guardian-graphics-profile.v1","node_id":"<node>","campaign_attempt_prefix":"<campaign>-","source_home":"<original-home>"}`。
仅支持 current UID；按完整 GPU UUID 从 `nvidia-smi -q -x` 查真实 device minor，
不把 GPU ordinal 当 minor。每 attempt 的私有 HOME 只替换 NVIDIA application profile，
其余既存条目链接回原路径，保留 frozen recipe 的 cache 覆盖；原 HOME 不被该 helper 修改。
兼容链接仍可写穿透，HOME 字符串和新建条目行为有差异，不是文件系统安全隔离。
`graphics-profile-receipt.json` 记录绑定、mask 和路径；启用前须自然排空并验证真实帧、
正常关闭及无跨卡 clients，不能凭 receipt 或占卡认定修复或实验成功。

guardian 对启动前失败、已启动子进程和正常完成使用同一生命周期：只有真实回收全部
子进程后才写 `reaped` 终态，`failure.phase/type` 保留失败发生阶段与原因。基础设施
probe 不套用 worker 的 graphics opt-in；已回收的失败 probe 由下一次原有资源探测重新
检查，不消耗实验 attempt。guardian 丢失且无终态时仍是 unknown，不能凭空卡认定清理成功。
controller 在 `resource_wait` 时保持原进程，沿用已有 refresh/backoff 和资源预算；
资源恢复后正常补位，不新建调度层。最终状态的 `stop_reason/stop_signal` 区分完成、
显式停止和控制异常，旧 `outcome=interrupted` 本身不再被解释为收到过信号。

## 控制线程与 IO 边界

中央 RPC 使用历史 IO pool 和 lane Future；本地 worker 监督仍独立于中央连接。
恢复未保留后续批量调用和缓存优化，不承诺与那些版本具有相同的吞吐或收尾延迟。
SSH 子进程存活时保留长连接预算；子进程退出（包括退出码 0）后立即进入原退避，
不耗尽剩余连接等待。worker 进度期限与实验 retry policy 不受此处理影响。
节点初始化的只读 descriptor／node_view 请求共享既有的 90 秒总预算，不再被正常
RPC 的 30 秒单次上限提前截断；初始化结束后恢复正常 RPC 上限，不延长 worker 期限。
单次状态采集超时暂保留已验证的私有连接，下一次采集前用独立的有界 HTTP 探测
确认反向通路；本地 mux 存活不代表远端可达。仅真实 HTTP 成功清除失败计时，持续
失败 300 秒后关闭自己的 master，沿原退避重连，避免在坏 TCP 流上反复重建转发。
正常关闭先尝试取消自己的精确转发。不取消其他 SSH 会话的转发、不清理未知
监听进程；原会话不可找回且端口仍被占用时，使用明确记录的同批基础设施 lineage。
控制链路使用普通 SSH 传输，关闭额外的 SSH 压缩；RPC 已有自身的 gzip 压缩。
连接只读取 fleet 声明，使用 `ssh -F /dev/null`，避免个人 SSH 配置改变密码套件、
路由或复用行为；host、user、port、identity 和跳板均应明确写入 fleet，跳板省略端口
时使用 22。仍执行正常 host key 校验，不修改系统 MTU 或共享 SSH 配置。
容量预留及释放使用非阻塞锁，争用时沿用有界 admission 退避或保留已确认待释放的
reservation；后续轮询沿历史路径继续补位，不增加实验 attempt。
这些处理不增加调度服务，不改变实验或重试策略；网络中断仍会暂停依赖中央确认的补位，
但不阻塞控制循环及本地 worker 监督。关闭时若有副作用的 IO 尚未结束，保留 controller 锁。
