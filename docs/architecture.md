> v0.3.0 在本运行时上增加 inference Infra Campaign：任务/平台合同、Skill 适用性、公开反馈候选迭代与独立终验。见 [领域合同](infra-contract.md)。底层运行时保持 C2 的进程、租约和证据设计。

# 架构与执行边界

> 想先了解整体设计、每个设计的理由和尚未解决的问题，读 [架构设计说明](design-overview.md)。本文描述运行时层面的执行边界。

控制面负责目标、候选、可选模型决策与工程 Worker；执行面负责不可变任务、设备资源和事实记录。任务身份独立于 LLM 会话。当前 Router 可以选择已注册任务，新的代码与策略仍由外部工程 Worker 或负责人形成新 manifest。

| 模块 | 职责 | 实现 |
|---|---|---|
| Infra project | 三类领域任务、目标/参考/测量合同和注册阶段 | `oak_forge.infra` |
| Campaign | 冻结任务、预算、共享阶段、失败分类与阶段重试、公开反馈候选迭代、终验停止与经验草稿 | `oak_forge.campaign` |
| Skill applicability | 按声明元数据选择、排除或要求核对，冻结 sidecar/resources | `oak_forge.catalog` |
| Legacy fixture | 显式 v0.2 五角色 CPU 示例 | `oak_forge.project` |
| Worker SDK | 接入当前注册任务、命令证据、消息与声明输出 | `oak_forge.worker` |
| Workflow | 冻结 DAG、输入/Skill 哈希、阶段回执、阶段 attempt 与评测合同 | `oak_forge.workflow` |
| Router | 从 ready 集合选阶段；每次使用有界快照 | `oak_forge.router` |
| Runtime | supervisor、事件、消息、资源锁、版本与尝试隔离 | `oak_forge.runtime` |
| Skill registry | 显式本地目录发现、重名检查、内容变化检测 | `oak_forge.skills` |
| Acceptance | 按冻结阈值拒收缺失、非有限或不达标测量 | `oak_forge.acceptance` |
| Artifact store | SHA256 内容存储与独立 producer lineage | `oak_forge.artifacts` |
| Device adapter | 显式 adb/serial，只读 inventory，模型运行工具由项目接入 | `oak_forge.platform` 与用户 Worker |

任务提交时写入 SQL、outbox 与事件。detached supervisor 获取所需资源集合，建立子进程身份与启动屏障后才 exec 用户命令。子进程使用独立 session；启动的控制终端退出不会关闭它的输入输出。runner 以 PID、boot_id、starttime 判断归属。任务级 `NPU_RUNTIME_*` 变量保留自实验 ABI，用于子工具验证继承资源租约。

同一个 job_id 与相同 spec 重复提交会返回同一任务；不同 spec 复用 ID 会拒绝。候选 revision 与 stage attempt 限制旧结果发布。并发的 workflow coordinator 由 workspace flock 拒绝；底层 supervisor 另有每任务锁。

状态与 steer/observe/cancel 消息可以在任务运行时独立读写。`steer` 是持久消息，Worker 需要显式读取并确认；它不是自动修改执行中的命令。host cancel 只作用于确认归属的主机进程；远端板卡进程不在这个保证内。

coordinator 将自身 owner、running/stopped 状态落盘；暂停时间上限会记录 paused，并保留已提交任务。status 在同一执行主机上展示实际 job 状态。Worker 子工具通过 SDK 保持同一进程组并继承租约，不另开失去管理的 session。

代码层的独立 evaluator 是另一阶段与另一组冻结命令/输出。生产环境若需要对抗性隔离，应使用独立 UID、容器或主机及只读 reference；本版本的角色标签不提供该隔离。

## v0.3.0 之后新增的机制

**阶段 attempt。** Workflow 为每个阶段维护 attempt 编号（`attempts.json`）。重试时给该阶段和已运行的下游阶段分配新编号和新 job ID，kernel 的 `stage_heads` 随之指向新 attempt，旧 job 即使还有残留进程也无法再发布产物。旧回执和输出移入 `attempts/STAGE/aN/`。新编号先落盘，再移动文件；中途崩溃时下一个 tick 先把移动做完，再提交新 job。被 evaluator 拒收的阶段及其上游不能重试。

**失败分类。** Campaign 把停止的 workflow 归入四类。公开门槛失败属于候选，可重试或换候选；进程失败属于基础设施，候选保持活动等待 `retry-stage`；协调器自身报错不判定任何阶段；独立 evaluate 的不达标结论是终局。evaluate 进程失败时，只有它已发布格式合格且不达标的测量才算终局。

**共享阶段与候选谱系。** 与假设无关的阶段在 `CAMPAIGN/shared/` 作为独立 workflow 只运行一次，其回执和输出被每个候选冻结为输入。带 `parent` 的候选冻结父候选的 outcome 和回执。候选的 outcome 文件按关闭顺序编号，是已关闭候选的唯一事实来源；候选选择、迄今最优和交付候选都由它们计算，不依赖状态文件。

**读写分离。** kernel 的状态查询、事件读取和取消轮询使用共享 flock 下的只读视图，不开写事务、不做目录 fsync；写入仍然在排他锁下串行。假设注册表有独立的锁，注册新假设不需要等协调器。

**校验的两条路径。** 协调器 tick 用 stat 签名判断冻结文件是否需要重读；第一个 tick、每 300 秒和报告完成之前完整重读。job 启动前的完整哈希由 kernel 负责，不受此影响。只读命令报告漂移，执行命令遇到漂移即拒绝。

**进程环境与评测接入。** 阶段进程只继承基础白名单和声明的环境变量。工具的 inputs 只冻结并交接给自己的阶段。`capture: "stdout"` 让评测进程只打印结果，由协调器写入测量文件，评测因此可以放到没有工作区写权限的账户或容器里。框架不创建这些身份，也不核验评测进程实际使用的身份。

**资源策略。** 资源之间的依赖、追加和让行关系是 runtime 配置里的数据。未声明时使用默认策略，其内容就是原先写在 kernel 里的 ADB 设备规则。等待租约可设超时，超时的 job 从未启动。

故障经验形成的具体设计：固定打开的数据库锁 FD 避免 NAS 每次 poll 都 OPEN；本地 RLock 保护同 FD 多线程；不确定执行状态不自动重放；归档相同字节时保留新执行 lineage。运行于 NAS 的多主机数据库、任意 fork、NPU 任务接管均不属于当前承诺。
