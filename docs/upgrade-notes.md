# 升级说明：v0.3.0 之后的变化

本文说明 v0.3.0 发布后合入的改动、需要调整的配置和验证范围。版本号尚未变更，条目与 [CHANGELOG](../CHANGELOG.md) 的 Unreleased 一节对应。字段的完整列表见 [配置与状态参考](configuration.md)。

## 升级前先看这三条

1. **旧 Campaign 不能续跑。** Campaign 冻结了框架源码的 SHA，升级后 `infra run` 会因输入漂移拒绝执行。`infra status` 和 `infra context` 仍可读取旧 Campaign 的历史，并在 `integrity` 字段里列出漂移项。需要继续的任务创建新 Campaign。
2. **阶段进程不再继承全部环境变量。** 只继承基础白名单和显式声明的变量。依赖 SDK 路径、设备序列号、代理等变量的工具，把变量名加入 `project.json.env_passthrough` 或对应工具的 `env_passthrough`。
3. **新项目的布局变了。** `init` 生成的 task 默认把 `inventory/reference/profile` 设为共享阶段，这三个阶段的输出在 `CAMPAIGN/shared/`。已有项目的 `task.json` 没有 `shared_phases` 字段，行为不变。

## 行为变化

| 方面 | v0.3.0 | 现在 |
|---|---|---|
| 工具非零退出、超时、失联 | 候选记为终局，Campaign 停止且无法继续 | 候选保持活动，修复后 `infra retry-stage` 续跑 |
| 协调器自身出错 | 记为候选的 `E_TOOL` 终局 | `E_COORDINATOR`，不关闭候选；存储类错误先自动重看 3 次 |
| evaluate 崩溃或超时，未产出结论 | `E_FINAL_ACCEPTANCE`，永久关闭 | 基础设施失败，可重试 evaluate |
| evaluate 判定不达标 | `E_FINAL_ACCEPTANCE`，永久关闭 | 不变 |
| 退出码 0 但缺少声明的输出 | 协调器报错停止 | 该阶段记为 `invalid_output` |
| inventory、reference、profile | 每个候选各跑一次 | 可在 Campaign 级只跑一次 |
| 公开门槛失败 | 立即换下一个候选 | 可先在候选内重试，再换候选 |
| 候选选择 | 第一个匹配的假设 | `priority`、`parent`，可选模型挑选 |
| 首个候选通过终验 | Campaign 完成 | 不变；配了 `objective` 时继续择优 |
| 运行期间 `infra propose` | 被协调器的锁拒绝 | 可用 |
| 公开门槛 | 固定 4 个内置指标 | 可声明任意数值指标、阈值和类别 |
| 后端 | 仅 `qairt-htp` 与 `cpu-fixture` | 可在 task 中声明适配器 |
| 阶段超时 | 全部阶段共用一个值 | 工具可单独设置 |
| 工具 `inputs` | 冻结并交接给所有阶段 | 只属于声明它的阶段 |
| 项目里的四份 JSON | 被 Campaign 当作冻结输入 | 内容已复制进 Campaign，之后修改不算漂移 |
| `status` / `context` 遇到漂移 | 报错退出 | 照常输出，带 `integrity` |
| tick 中的校验 | 每次重新哈希全部冻结输入和已发布输出 | stat 签名未变时不重读字节，见下 |
| job 状态查询 | 排他锁、写事务、目录 fsync | 共享锁的只读视图 |
| 等待资源租约 | 无限等待 | 可设 `queue_timeout_s` |
| 预算用尽 | 排队中的 job 保留，之后仍可能启动 | 取消尚未开始执行的排队 job |
| 资源规则 | `adb_sync/adb_control/board` 写死在 kernel | 作为默认策略数据，可由 `resource_policy` 替换 |
| evidence 的 SHA | Worker 必须自报 | 可省略，回执记录框架自己计算的 SHA |

## 新增配置一览

| 位置 | 字段 |
|---|---|
| `project.json` | `env_passthrough`、`resource_policy` |
| `task.json` | `shared_phases`、`adapters`、`objective`、`acceptance.public` |
| `task.json.budget` | `candidate_retries`、`queue_timeout_s`、`router_calls` |
| `tools.json.PHASE` | `retries`、`timeout_s`、`env_passthrough`、`capture` |
| 假设 | `parent`、`priority`、`on_accepted` |
| workflow manifest | `env_passthrough`、`resource_policy`、阶段的 `retries`、`queue_timeout_s`、`stdout_output` |
| argv 占位符 | `{shared}`、`{parent}` |

新增命令：`oak-forge infra retry-stage`、`oak-forge infra resolve`、`oak-forge retry`。`infra run` 增加 `--model`，`context` 增加 `--allow-drift`，`jobs init` 增加 `--policy`。

## 迁移清单

- 列出每个工具运行时读取的环境变量，加入 `env_passthrough`。确实需要继承全部环境时写 `["*"]`，Router key 仍不会继承。
- 启用 `shared_phases` 的项目，把候选阶段工具里读取 reference、profile、inventory 输出的路径改为 `{shared}/...`。共享阶段的工具不能使用 `{proposal}`。
- 依赖“其他阶段的工具 inputs 也在本阶段交接里”的 Worker，改为在自己的阶段声明这些 inputs。
- 解析 `adb_requires_board_lease`、`adb_transport_not_configured` 错误码的脚本，改用 `resource_requires_lease`、`implied_resource_not_configured`。
- 外层 Agent 的轮询逻辑增加对 `failure_class`、`E_COORDINATOR` 和 `integrity` 的处理，见 [Agent 指南](agent-guide.md)。

## 校验的快速路径

协调器每个 tick 都会核对冻结输入和已发布的阶段输出。现在的规则：

- 文件的 inode、大小、mtime、ctime 都没变，且上次读字节时它已至少 2 秒未被修改，本 tick 不重读字节。
- 以下时刻一定完整重读：协调器启动后的第一个 tick；距上次完整核对超过 300 秒；报告 workflow 完成之前。
- kernel 在每个 job 启动前仍然完整哈希全部冻结输入，这一条没有变。

因此“改了内容又把 mtime 改回去”会因 ctime 变化被下一个 tick 发现。绕过 stat 的修改最迟在 300 秒内或完成前被发现；对冻结输入的修改不会带入任何新启动的 job。

## 验证范围

- 单元与端到端测试共 107 个，覆盖上表每一项行为。
- 这些测试是在 macOS 上通过一个测试专用垫片运行的。垫片模拟 Linux 的进程身份信息，不属于本仓库。它验证框架逻辑，不验证 Linux 的信号、pidfd 和进程组行为。
- `tests/runtime_fault_suite.py` 未运行，需要真实 Linux。kernel 的环境变量构造、只读事务、排队超时和资源策略都有改动，合入前应在 Linux CI 上跑完整流程。
- 评测隔离只验证了管道：用同一用户下的替身脚本测试了 `capture: "stdout"` 和环境变量白名单，没有用真实的 `sudo` 或容器运行。
- `infra run --model` 用假的 Router 测试了选择、回退和额度，没有调用真实的模型服务。
