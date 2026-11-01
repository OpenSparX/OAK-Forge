> v0.3.0 在本运行时上增加 inference Infra Campaign：任务/平台合同、Skill 适用性、公开反馈候选迭代与独立终验。见 [领域合同](infra-contract.md)。底层运行时保持 C2 的进程、租约和证据设计。

# 架构与执行边界

控制面负责目标、候选、可选模型决策与工程 Worker；执行面负责不可变任务、设备资源和事实记录。任务身份独立于 LLM 会话。当前 Router 可以选择已注册任务，新的代码与策略仍由外部工程 Worker 或负责人形成新 manifest。

| 模块 | 职责 | 实现 |
|---|---|---|
| Infra project | 三类领域任务、目标/参考/测量合同和注册阶段 | `oak_forge.infra` |
| Campaign | 冻结任务、预算、公开反馈候选迭代、终验停止与经验草稿 | `oak_forge.campaign` |
| Skill applicability | 按声明元数据选择、排除或要求核对，冻结 sidecar/resources | `oak_forge.catalog` |
| Legacy fixture | 显式 v0.2 五角色 CPU 示例 | `oak_forge.project` |
| Worker SDK | 接入当前注册任务、命令证据、消息与声明输出 | `oak_forge.worker` |
| Workflow | 冻结 DAG、输入/Skill 哈希、阶段回执与评测合同 | `oak_forge.workflow` |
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

故障经验形成的具体设计：固定打开的数据库锁 FD 避免 NAS 每次 poll 都 OPEN；本地 RLock 保护同 FD 多线程；不确定执行状态不自动重放；归档相同字节时保留新执行 lineage。运行于 NAS 的多主机数据库、任意 fork、NPU 任务接管均不属于当前承诺。
