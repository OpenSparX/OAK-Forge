# 升级说明：v0.3.0 之后的变化

本文说明 v0.3.0 发布后合入的改动、需要调整的配置和验证范围。版本号尚未变更，条目与 [CHANGELOG](../CHANGELOG.md) 的 Unreleased 一节对应。字段的完整列表见 [配置与状态参考](configuration.md)。

## 升级前先看这四条

1. **旧 Campaign 不能续跑。** Campaign 冻结了框架源码的 SHA，升级后 `infra run` 会因输入漂移拒绝执行。`infra status` 和 `infra context` 仍可读取旧 Campaign 的历史，并在 `integrity` 字段里列出漂移项。需要继续的任务创建新 Campaign。
2. **阶段进程不再继承全部环境变量。** 只继承基础白名单和显式声明的变量。依赖 SDK 路径、设备序列号、代理等变量的工具，把变量名加入 `project.json.env_passthrough` 或对应工具的 `env_passthrough`。
3. **新项目的布局变了。** `init` 生成的 task 默认把 `inventory/reference/profile` 设为共享阶段，这三个阶段的输出在 `CAMPAIGN/shared/`。已有项目的 `task.json` 没有 `shared_phases` 字段，行为不变。
4. **`acceptance.paired` 的每一项都要加 `statistic`。** 这是个破坏性改动，但 `acceptance.paired` 本身是 Unreleased 功能，没有发布过的项目会受影响。原先不写统计量就按比值判定，于是把 p 值声明成成对门槛可以通过校验、再被静默算成比值。现在 `ratio` 要显式写出来，配对二元结果用新的 `discordant_sign`。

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
| `acceptance.paired` | 一律按比值判定，声明里不写统计量 | `statistic` 必填，另有配对二元结果的精确检验 |
| 纯 CPU 的真实测量 | 只能声明 `cpu-fixture`，证据校验被一起关掉 | 新增内置 `cpu-measured`：无加速器，证据照常校验 |
| `infra start` | 只把磁盘上的字节钉为基线 | 同时与记录的发布清单比对，差异记进 `framework` |
| `release_check.py` | 不读自己记录的发布清单 | 读，并在 `release_manifest` 里报出差异 |
| `doctor` | 只给 `execution_ready` 真假 | 加 `missing`、`role`，并说明阶段工具可用别的解释器 |
| `skill_roots` 指向不存在的目录 | 抛 `FileNotFoundError` | 进 `configuration_issues` |
| `infra digest` 的候选状态 | 活动候选也只写 `open` | 活动候选写 `active` |
| 性能门槛 | 单次测量的绝对值 | 可声明为成对门槛：按同作业的候选/基线比值判定，余量小于噪声不算通过 |
| 公开门槛的容差 | 人为指定 | 可从参考实现自身的误差校准 |
| 择优 | 数值更好即取代 | 增益超过测量噪声才取代 |
| 了解历史结果 | 逐个翻候选目录 | `infra digest` 输出固定结构的轨迹摘要 |
| 工具脚本里吞掉异常、忽略退出码 | 不检查 | 声明 `discipline` 后，创建 Campaign 前检查项目工具，未声明的写法是配置问题 |
| 候选改动的写法和报告 | 不检查 | `implement` 之后多一个 `implement_gate`；不合格记为 `E_DISCIPLINE`，重做实现而不换假设 |
| 兜底路径 | 不可见 | 必须标 `oak-fallback: 标识` 并在任务里声明；位置列在计划和摘要里 |
| 工具对坏输入的反应 | 不检查 | 可为阶段声明 `canary`；工具接受坏输入记为 `E_CANARY`，真正的阶段不运行 |
| 假设和报告里的自造术语 | 不检查 | 声明 `discipline.glossary` 后，未定义的术语拒绝注册或判为不合格 |
| `init` 生成的真实项目 | 无 `discipline` | 默认带一份空的 `discipline`；`--fixture` 样例不带 |
| 换会话或对话被压缩后接手 | 读 `status`、`context`、`digest` 自己拼 | `infra resume` 给一份大小有上限的简报，含由状态推出的下一步 |
| Agent 的决定、假定和疑问 | 只在对话里 | `infra note` 写成记录，框架原样送回简报和交接；假设可带 `rationale` |
| 精简交接（`--brief`） | 只有阶段信息和回执路径 | 另带当前假设、公开反馈路径、任务和记录的指针；`retries` 只留最近 3 次 |
| 阶段交接 | 不带记录 | 带与本候选有关的未关闭记录，最多 12 条 |
| `status --since` 被唤醒时 | 只有事件 | 附带 `resume` 命令 |
| 对方定下的边界 | 写在文档或 Worker 脚本里 | `interfaces` 声明接口合同；每条条件必须有规则相同、且在公开数据上被测到的门槛 |
| 门槛的测量值写成常量 | 不检查 | 声明 `discipline` 后标为 `constant_gate_value` |
| 依赖另一个 Campaign 的交付物 | 手工把文件列为资产 | `upstream` 钉住对方交付的候选，提供 `{upstream:名字}` 占位符，并在对方登记 |
| 上游交付了新的候选 | 不知道 | 两边状态里的 `stale` 为 true，简报的 `attention` 说明 |
| 针对新的上游重做 | 从零开始 | `predecessor` 带入旧 Campaign 的候选、死路和未关闭记录，只作背景 |

## 新增配置一览

| 位置 | 字段 |
|---|---|
| `project.json` | `env_passthrough`、`resource_policy` |
| `task.json` | `shared_phases`、`adapters`、`objective`、`acceptance.public`（含 `calibrate`）、`acceptance.paired`（每项含必填 `statistic`）、`discipline`（`fallbacks`、`glossary`、`report`）、`interfaces`、`upstream`、`predecessor` |
| 测量文件 | `pairs`（成对样本）、reference 输出里的 `self_error` |
| implement 输出 | `sources`、`report`（声明了 `discipline` 时） |
| `task.json.budget` | `candidate_retries`、`queue_timeout_s`、`router_calls` |
| `tools.json.PHASE` | `retries`、`timeout_s`、`env_passthrough`、`capture`、`canary` |
| 假设 | `parent`、`priority`、`on_accepted`、`rationale` |
| workflow manifest | `env_passthrough`、`resource_policy`、阶段的 `retries`、`queue_timeout_s`、`stdout_output` |
| argv 占位符 | `{shared}`、`{parent}`、`{canary}`、`{upstream:名字}` |

新增命令：`oak-forge infra retry-stage`、`oak-forge infra resolve`、`oak-forge infra digest`、`oak-forge infra resume`、`oak-forge infra note`、`oak-forge retry`、`python -m oak_forge.discipline scan`。Worker SDK 新增 `ctx.notes()` 和 `ctx.note()`。`infra run` 增加 `--model`，`context` 增加 `--allow-drift`，`jobs init` 增加 `--policy`。

## 迁移清单

- 列出每个工具运行时读取的环境变量，加入 `env_passthrough`。确实需要继承全部环境时写 `["*"]`，Router key 仍不会继承。
- 启用 `shared_phases` 的项目，把候选阶段工具里读取 reference、profile、inventory 输出的路径改为 `{shared}/...`。共享阶段的工具不能使用 `{proposal}`。
- 依赖“其他阶段的工具 inputs 也在本阶段交接里”的 Worker，改为在自己的阶段声明这些 inputs。
- 解析 `adb_requires_board_lease`、`adb_transport_not_configured` 错误码的脚本，改用 `resource_requires_lease`、`implied_resource_not_configured`。
- 外层 Agent 的轮询逻辑增加对 `failure_class`、`E_COORDINATOR` 和 `integrity` 的处理，见 [Agent 指南](agent-guide.md)。
- 已有的 `acceptance.paired` 每项加上 `"statistic": "ratio"`，否则 `infra plan` 报配置问题。逐项对错这类 0/1 指标改用 `discordant_sign`。
- 纯 CPU 但用真数据测量的项目，后端从 `cpu-fixture` 换成 `cpu-measured`，scope 写 `cpu_measured`，并补齐 `workload/reference/io_contract` 三类清单。
- 给已有项目打开编码纪律：在 `task.json` 加 `"discipline": {"fallbacks": {}, "glossary": {}}`，先跑 `infra plan` 看工具脚本里被标出的位置。逐条处理：让错误直接失败，或标上 `oak-fallback: 标识` 并在 `fallbacks` 里写明理由。implement 工具在 `implementation.json` 里补 `sources` 和 `report`。
- 打开编码纪律后候选链路多一个 `implement_gate` 阶段，声明了 `canary` 的阶段前多一个 `阶段名_canary`。绑定目标合同的项目要在合同的 `stages` 里列出它们。解析阶段名列表的脚本同样需要更新。
- 外层 Agent 的提示词或流程里加两条：接手或被压缩后先跑 `infra resume`；做了决定、有了假定或疑问时用 `infra note` 写下来。把交接转给编程 Agent 的 Worker 改用 `ctx.handoff(brief=True)`。
- 解析精简交接的脚本注意新增的 `infra`、`notes` 字段，以及 `retries` 现在最多 3 条。
- 要让 `framework.verified` 为真，发布时用 `scripts/release_check.py` 的 `release_manifest` 输出更新 `evidence/release-validation.json`。开发期不一致是正常的。

## 校验的快速路径

协调器每个 tick 都会核对冻结输入和已发布的阶段输出。现在的规则：

- 文件的 inode、大小、mtime、ctime 都没变，且上次读字节时它已至少 2 秒未被修改，本 tick 不重读字节。
- 以下时刻一定完整重读：协调器启动后的第一个 tick；距上次完整核对超过 300 秒；报告 workflow 完成之前。
- kernel 在每个 job 启动前仍然完整哈希全部冻结输入，这一条没有变。

因此“改了内容又把 mtime 改回去”会因 ctime 变化被下一个 tick 发现。绕过 stat 的修改最迟在 300 秒内或完成前被发现；对冻结输入的修改不会带入任何新启动的 job。

## 验证范围

- 单元与端到端测试共 170 个，覆盖上表每一项行为。
- **2026-11-18 这一版在真 Linux 上验证过，零改动全过**：`doctor` `execution_ready: true`、全量 170 个测试（无跳过）、`tests/runtime_fault_suite.py` PASS 8 项、`scripts/verify_onboarding.py` 13 项、`scripts/release_check.py` 通过。执行机是 128 核的 CPU 主机，Linux 5.4，Python 3.10.12，以 `PYTHONPATH` 从源码运行，未安装、未联网。验证之后只改了文档。
- 这是一次手工运行，不是仓库 CI 的结果。没有用到真实加速器、开发板或 ADB。
- 2026-11-17 在同一台主机上验证过上一版（117 个测试），并跑过一个真实量化任务的两个候选。2026-11-18 用这一版打开 `discipline` 把同一个任务重跑了一遍，数值逐位一致；计划检查在项目的测量脚本里拦下一处吞异常，反向测试、实现门槛、记录和接手简报都走了真实路径。
- 开发期的日常运行用的是 macOS 测试垫片。垫片模拟 Linux 的进程身份信息，不属于本仓库，不验证 Linux 的信号、pidfd 和进程组行为，所以每一批改动合入前都应在 Linux 上重跑。
- 编码纪律的端到端测试用一段固定脚本扮演 Worker：第一轮写出吞异常的代码和带未定义术语的报告，读到门槛反馈后改正。没有接真实的编程 Agent。反向测试只在不带资源租约的阶段上跑过。
- 评测隔离只验证了管道：用同一用户下的替身脚本测试了 `capture: "stdout"` 和环境变量白名单，没有用真实的 `sudo` 或容器运行。
- `infra run --model` 用假的 Router 测试了选择、回退和额度，没有调用真实的模型服务。
- `discordant_sign` 的 p 值用整数算术计算，测试覆盖平局（b=5/c=4 与无不一致对，两者都得 1.0）、单边（10:0 得 2/2¹⁰）、不显著（6:4 得 0.7539）和非 0/1 输入的拒绝；它没有和任何统计软件包交叉验证过。
