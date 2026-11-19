> v0.3.0 默认使用领域 Campaign，见 [领域合同](infra-contract.md)。本文描述底层 workflow 接口；旧五角色项目须用 `init PATH --template cpu-fixture` 生成。

# 运行手册

## 日常定位顺序

1. `status --workspace ...`：工作流结果、coordinator 记录/存活及实际 jobs。
2. `jobs --root .../runtime status`：找到 stage 对应 job ID。
3. `jobs ... tail JOB_ID`：读 Worker 输出；必要时查看 runner.log。
4. 使用 SDK 的阶段查看 `commands/COMMAND_ID/{request,receipt}.json` 和两个日志流。
5. 核对 `receipts/STAGE.json`、输入/输出哈希，再决定恢复动作。

| 状态或错误 | 含义 | 处理 |
|---|---|---|
| execution_ready false | 当前解释器不能当协调器，缺项见 `missing` | 换一个解释器或主机跑 `infra run`；阶段工具不受此限，可在 argv 里写另一个解释器的绝对路径（`worker_interpreters` 一栏说明了这点）。doctor 不探测远端 |
| workspace already frozen | 已有不可变计划 | 同一 workspace run 恢复，或新建 workspace |
| pinned input / Skill drift | 冻结后输入改变 | 保留旧记录，新候选重新冻结。`infra status` 的 `integrity.drift` 和 `context --allow-drift` 列出具体文件 |
| waiting_resources | 请求的合作资源尚未释放 | 检查同锁使用者，保留排队证据。设了 `queue_timeout_s` 时超时后记为 timed_out |
| failed | 工具失败或执行器异常 | 查看退出码和 stderr，不只看最后一行 |
| rejected | 独立评测不达标 | 保留失败；不把独立终验作为自动调参反馈 |
| invalid_output | 退出码为 0 但声明的输出缺失或无法解析 | 修复工具或环境后显式重试该阶段 |
| E_COORDINATOR | 协调器自身读状态或核验出错，没有阶段被判定失败 | 排除原因后同一 workspace run |
| orphaned / interrupted | runner/child 归属或执行结果不确定 | 先核实外部效果，不自动重放；进程结束后可显式重试该阶段 |
| paused | coordinator 本次时间上限到达 | jobs 可继续；同一 workspace run 接管调度 |
| completed + accepted null | 未配置独立验收合同 | 可报告流程完成，不能报告质量验收通过 |

## 主机与资源

同一个 workspace 固定到初始化主机，不直接挂载到另一台机器继续写 SQLite。所有争用同一物理资源的任务使用同一个绝对锁文件。网络文件系统上依赖合作式 flock、SQLite DELETE/FULL 和目录 fsync，不能据此宣称分布式 exactly-once。

coordinator 与 job 分离。聊天或 SSH 断开不停止 detached 进程；主机重启会改变进程身份，需重新接管并判断不确定状态。通过 systemd/容器管理器运行时，应由部署者明确 stop/restart 对整个进程组的影响；不要假定进程管理器只停止聊天客户端。

## 外部服务与凭据

Router 仅从 OAK_FORGE_API_KEY 环境读取凭据，默认只发送阶段摘要/状态，真实厂商调用需要用户配置模型名。状态不变时不重复调模型。API 调用预算先占额再发请求，崩溃不抹去已花预算。

不要在 argv、版本化 manifest 或日志中放凭据。工程 Agent 的凭据与 Router 分别配置。恢复后台 Router 时需要重新提供环境；框架不会在磁盘上保留 Key。

## 交付给同事

给出产品版本、项目源码/配置、workspace 位置、固定执行主机、资源锁约定、阶段 handoff、候选/制品 SHA、验收回执、外部工具依赖及未验证范围。模型、SDK 和内部 Skill 库通过各自的授权渠道接入，不打进框架仓库。
