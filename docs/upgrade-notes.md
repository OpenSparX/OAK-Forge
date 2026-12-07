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

## 2026-12-01（v0.5.1 候选）：离线回放、进程内计时加固、测量预算

论文一的回放命令、补上进程内计时漏洞的 `oak_forge.timing`，以及门槛记录里的测量预算，详见 [v0.5.1 版本说明](release-notes-v0.5.1.md)。版本号 `0.5.1rc1`，在主干上打了 tag `v0.5.1rc1`，没有在智能体实验里检验过。

| 以前 | 现在 |
|---|---|
| 换一条裁决规则要重跑 Campaign | `infra replay --campaign C` 用存下的测量离线重判每次晋级，核对当时的结论（`fidelity`），不写入 Campaign |
| 测量工具在本进程内用自己的函数计时，候选导入时可以改它，或对重复输入返回缓存 | `oak_forge.timing`：导入候选前取下计时原语，输入每对原地换新并核对输出，Triton 启动计数，失败计入 `timing_integrity_failures` |
| 门槛记录不说这次判定花了多少测量 | 门槛记录和终验结论带 `budget`（每侧样本对数、`other_job`、`measurement_wall_s`、`job_s`），`records.check_gate` 重算核对 |

需要的改动：

- 不需要改配置。比较整条门槛记录或终验回执的脚本注意新字段 `budget`。
- GPU kernel 任务的测量工具建议改用 `oak_forge.timing`，并在 `acceptance.gates` 和对应阶段的 `acceptance.public` 里加 `"timing_integrity_failures": {"max": 0}`；想让预算里有测量秒数，工具报告 `measurement_wall_s`（`clock.report` 会写）。

## 2026-11-30（v0.5.0）：产物没变不再测、生产侧热修、GPU 适配与租约

业务侧两份评审（基于 v0.4.0 和 8B、27B 实战）列为 P0 的几项，详见 [v0.5.0 版本说明](release-notes-v0.5.0.md)。没有在智能体实验里检验过。

| 以前 | 现在 |
|---|---|
| 产物和已判过的候选完全相同，也照样测一遍、读一次留出集 | 生产工具声明了产物时，测量前的 `artifact_gate` 逐字节比较，相同即 `E_NO_OP` 结案（`same_as`）；`task.no_op` 可指定或关闭 |
| 改了训练、导出脚本就是漂移，只能 rebase | `infra hotfix --stage 阶段 --reason 原因` 重新钉住只属于生产侧的工具文件；`--rerun` 重跑打开着的候选；outcome 和交付记录写明 `hotfixes` |
| 内置适配器只有 ADB 板卡和 CPU | 新增 `cuda-gpu` 适配器和 `probe --cuda`：核对产品名、CUDA 版本、计算能力，卡上不能有别的进程，target 可固定 `allow_tf32` |
| 资源只有本机锁文件 | `project.json` 的 `lease_hooks` 把外部 GPU 池接进 job 执行器：acquire（退出码 75 继续排队）、renew、release（一定执行，执行器死后由 reconcile 补调），租约写进回执 |
| 框架自己的源码有未标记的吞异常 | 两处标成声明过的兜底，`discipline scan --framework` 为 0 处违规 |
| 版本目录平铺拷贝 | 一个 Git 主干，每个版本一个 tag |

需要的改动：

- 不需要改配置。要用 E_NO_OP，让 implement/compile/deploy 工具在 `outputs` 里声明真正的产物（路径在 `{workspace}/` 下）。
- 解析候选阶段列表的脚本注意新的 `artifact_gate`；绑定目标合同的项目要用这项检查，就在合同的 `stages` 里列出它。
- 用 GPU 的项目：后端换成 `cuda-gpu`，target 填 `soc_model`（如 `NVIDIA H20`）、`sdk_version`（如 `12.4`）、`compute_capability`（如 `9.0`），inventory 工具用 `probe --cuda --task {task}`；卡按阶段分配时把 inventory 留在候选链路里。
- 直接使用 `Kernel.initialize` 的代码注意新增的 `lease_hooks` 参数。

## 2026-11-26（v0.4.2）：晋级默认同作业计时

多轮智能体实验（v0.4.1，32 次运行）里，跨作业比较的晋级规则晋级了 4 个其实没变快的挑战者，同作业计时一个也没有。v0.4.2 把同作业计时设为默认，另修三处小问题，详见 [v0.4.2 版本说明](release-notes-v0.4.2.md)。

| 以前 | 现在 |
|---|---|
| `paired_with_incumbent` 默认关闭，晋级跨作业比较 | `beats_incumbent` + `min` + 成对 `ratio`/`ratio_bound` 指标时默认开启；`false` 才跨作业，`infra plan` 的 `cross_job_promotion` 列出仍跨作业的规则 |
| `probes.triton_launches` 包装 `JITFunction.run` | 包装驱动启动器类的 `__call__`；缓存编译句柄的调用也计数，Triton 3.0 之前报错 |
| 耐心未耗尽时的 `--past-patience` 静默无效 | 结果带 `past_patience.applied: false`，审计日志记 `past_patience_unused` |
| 未经比较的晋级记录只有 `promoted: true` | 每条晋级记录有 `rule` 和 `basis`；两条规则都声明时附 `top_k_check` |

需要的改动：

- 晋级规则满足上述条件、工具却不接收 `{incumbent}` 的任务会报配置问题。二选一：让工具接收 `{incumbent}`（擂主的工作目录），把挑战者与擂主交替计时，上报 `pairs[指标@incumbent]`；或在 `promote.<阶段>` 里写 `paired_with_incumbent: false`。
- 解析晋级记录的脚本注意新字段 `rule`、`basis`、`top_k_check`、`same_job_unavailable`，以及 `infra run` 结果里的 `past_patience`。
- 自己在 `JITFunction.run` 上计数的工具建议改用 `oak_forge.probes.triton_launches`，或同样在启动器上计数。

## 2026-11-21（续）：框架外做的产物交给框架判

两次智能体实验（12 次试点、88 次压力实验）里，框架的保护每一步都要付成本，收益只在 Agent 犯错时兑现，而能力强的 Agent 在这类任务里几乎不犯这些错。成本的主要来源是：交付只接受 Campaign 里被接受的候选，所以每一步都得作为阶段在框架里跑。这一批把保证从“过程”挪到“产物”：

| 以前 | 现在 |
|---|---|
| 只有在 Campaign 阶段里做出来的候选能交付 | `infra submit --entry 阶段 --file 名=路径` 把框架外做的产物注册为候选：文件复制进 `CAMPAIGN/submissions/ID/` 并记下 SHA，入口之后的每个阶段用冻结工具照常跑，先公开门槛、后终验，再照常 `infra deliver` |
| 交付记录只说明候选和回执 | 提交的候选在 `outcome.json` 带 `submitted`，交付记录带 `oak_forge.submission`：入口、被顶替的阶段、文件 SHA 和来源，并写明产物怎么做出来的不在覆盖范围内 |

保证不变：冻结的工具和输入、读留出集之前先过公开门槛、留出集次数上限、交付文件与终验结论之间的回执。这项改动没有在智能体实验里检验过。

需要的改动：

- 不需要改配置。想用这条路的项目，确认 `implement`/`compile`/`deploy` 工具把后续阶段要读的文件都声明成 `outputs`，路径写在 `{workspace}/` 下：提交时必须给齐入口阶段声明的产物。
- 解析候选计划阶段列表的脚本注意：提交的候选没有被顶替的阶段，入口阶段那一项的 `role` 是 `submission`；被跳过的阶段 ID 在 `external_stages` 里。
- 解析 `infra digest` 的脚本注意 `candidates` 和 `not_run` 里可能出现的 `submitted`、`intact`；`infra rebase` 的输出可能带 `dropped_submissions`。

## 2026-11-21：送终验的门槛、探索与续跑

智能体压力实验（88 次运行，2026-11-20）里，框架组的有效交付没有比对照组多。事后诊断找到框架自身的三处原因，这一批逐项改：

| 问题 | 以前 | 现在 |
|---|---|---|
| 公开门槛比终验门槛宽，没调好的候选被送去读留出集 | 冻结时不检查；实验里开发集筛选 −2.0 个点、终验 −1.5，框架组首次读取失败 8/20（对照 0/16） | 公开门槛的 `rule` 比同名终验门槛宽松时，`infra plan` / `infra start` 报配置问题；`infra plan` 另列出没有任何公开门槛测量的终验门槛（`unscreened_final_gates`） |
| 每次尝试都得是完整候选 | 没有低成本的开发循环；框架组调参次数约为对照组三分之一（7 对 20.5） | `infra explore`：同样的工具和公开门槛，没有 evaluate，不注册、不占预算、不是证据 |
| 终验拒绝即关闭调参 | 只能开新 Campaign，而新 Campaign 按项目账本照样计数 | 声明了 `holdout_uses` 且还有次数时调参继续；拒绝不触发任何假设，之后新注册的假设才能运行，注册记录和 `outcome.holdout_reads_before`、交付记录写明读过几次 |
| 冻结输入一变就停 | 拒绝信息只说漂移了哪个文件；框架组基线被替换后 9/19 没有交付 | 拒绝信息给出 `infra rebase` 命令；后继 Campaign 带上假设、记录和账本，先重测最好的候选 |
| 停下的输出不说还剩什么 | `infra run` 只给状态 | `infra run` / `infra status` 带 `budget` 和 `next` |

需要的改动：

- 公开门槛 `rule` 比终验宽松的任务要收紧它，或删掉 `rule` 沿用终验门槛。
- 依赖“终验拒绝后 Campaign 一定关闭”的脚本要看 `tuning_open`：声明了 `holdout_uses` 且还有次数时，拒绝后的状态是 `needs_review` + `tuning_open: true`，`infra propose` 不再报 closed campaign。
- 解析 `infra resume` 的脚本注意可能出现的 `explored` 列表和 `rebased_from`。

## 2026-11-19：终验统计、留出集预算与依赖钉住

一次模拟审稿查出终验和依赖上的几处缺陷，这一批逐项修正：

| 问题 | 以前 | 现在 |
|---|---|---|
| `discordant_sign` 没有方向 | 双侧 p 值：10 胜 0 负和 0 胜 10 负都得 0.00195，都能通过 `max: 0.05` | 单侧 “候选更好” 的精确 p 值，0 胜 10 负得 1.0；只能用 `max` 判定 |
| 无法表达非劣效 | 大 p 值被当成 “没有退化” | 新统计量 `paired_difference`：准确率差的单侧下置信界，门槛 `min: -δ` |
| `ratio` 的噪声带随样本对增加而变严 | 2% 噪声、真实 5% 加速，3 对通过 57.5%，5 对降到 31.9% | 保留 `ratio`；新增 `ratio_bound`（单侧 t 置信界），样本对越多越紧 |
| evaluate 非零退出时的终验判定 | 用原始报告重算，成对门槛的值缺失，已达标的结论被判成拒绝并关闭 Campaign | 和回执用同一个 `final_verdict` 计算；结论达标时归为环境故障、可重试 |
| evaluate 零退出但测量不合格 | 记为 `rejected`，当成终验拒绝关闭 Campaign | 记为 `invalid_output`，归类 `E_TOOL`，可重试 |
| 终验回执说不清测的是什么 | 只有门槛结果 | 回执里有 `binding`：本候选此前各阶段的回执和产物哈希、evaluate 自己的输入（含留出集）和它声明的平台身份；平台身份必须与冻结 target 一致 |
| 验收后继续搜索会反复读留出集 | 次数不限 | 有 `objective` 时必须声明 `budget.holdout_uses` |
| 新开 Campaign 重新获得留出集次数 | 按 Campaign 计数 | 按项目计数（`PROJECT/.oak-forge/holdout-ledger/`）；新留出数据用 `budget.holdout_set` 另立预算 |
| 交付 | 在框架之外手写交付文件 | `infra deliver` 核对冻结输入、回执和产物后写交付记录 |
| 上游依赖只钉了记录 | 改动上游产物、保留回执和 `outcome.json`，下游 `drift()` 为空 | 钉住回执记录的每个产物字节和 `consumes` 列出的文件；产物与自己的回执不符时 `infra plan` 报出 |
| 接手简报的 6000 字符不是硬上限 | 160 条终验门槛的任务简报约 1 万字符 | 门槛表、失败门槛、警告依次换成计数和指向；`size.floor` 给出不让位部分的大小 |

需要的改动：

- evaluate 工具的输出加上平台身份字段（适配器 `identity` 列出的那些，值取实际设备）。不加的话终验阶段会被判为输出无效。
- 有 `objective` 的任务在 `budget` 里加 `holdout_uses`。
- 用 `discordant_sign` 作 “不比基线差” 门槛的任务改用 `paired_difference`，在合同里写下允许的下降 δ 和置信水平。`discordant_sign` 现在只回答 “候选是否显著更好”。
- 解析接手简报的脚本注意 `omitted.compacted` 和 `size.floor`，以及被换成计数的 `acceptance.final_gates`、`focus`、`attention`。

## 校验的快速路径

协调器每个 tick 都会核对冻结输入和已发布的阶段输出。现在的规则：

- 文件的 inode、大小、mtime、ctime 都没变，且上次读字节时它已至少 2 秒未被修改，本 tick 不重读字节。
- 以下时刻一定完整重读：协调器启动后的第一个 tick；距上次完整核对超过 300 秒；报告 workflow 完成之前。
- kernel 在每个 job 启动前仍然完整哈希全部冻结输入，这一条没有变。

因此“改了内容又把 mtime 改回去”会因 ctime 变化被下一个 tick 发现。绕过 stat 的修改最迟在 300 秒内或完成前被发现；对冻结输入的修改不会带入任何新启动的 job。

## 验证范围

- 单元与端到端测试共 186 个，覆盖上表每一项行为。
- **2026-11-19 这一版在一台带 pidfd 的真 Linux 上零改动全过**：180 核主机，Linux 5.4，系统自带 Python 3.10.12，`doctor` `execution_ready: true`，186 个测试全过、无跳过（152 秒），`tests/runtime_fault_suite.py` PASS 8 项，`scripts/verify_onboarding.py` 13 项，`scripts/release_check.py` 通过。
- 同一天在另一台主机上也验证过（终验统计、留出集预算、依赖钉住、简报上限）：186 个测试全过、无跳过（229 秒），`tests/runtime_fault_suite.py` PASS 8 项，`scripts/release_check.py` 通过。执行机是 180 核的 CPU 主机，Linux 5.4，Python 3.13.5（conda），以绝对路径的 `PYTHONPATH` 从源码运行，未安装、未联网。这个解释器没有 `os.pidfd_open`，所以 `doctor` 报 `execution_ready: false`，`verify_onboarding.py` 停在它的第一条断言；上一版在同一台机器上 170 个测试同样全过（201 秒）。新增的 16 个测试在上一版源码上逐个运行都失败。
- 2026-11-18 的上一版在另一台真 Linux 主机上验证过，零改动全过：`doctor` `execution_ready: true`、全量 170 个测试（无跳过）、`tests/runtime_fault_suite.py` PASS 8 项、`scripts/verify_onboarding.py` 13 项、`scripts/release_check.py` 通过。执行机是 128 核的 CPU 主机，Linux 5.4，Python 3.10.12，以 `PYTHONPATH` 从源码运行，未安装、未联网。验证之后只改了文档。
- 这是一次手工运行，不是仓库 CI 的结果。没有用到真实加速器、开发板或 ADB。
- 2026-11-17 在同一台主机上验证过上一版（117 个测试），并跑过一个真实量化任务的两个候选。2026-11-18 用这一版打开 `discipline` 把同一个任务重跑了一遍，数值逐位一致；计划检查在项目的测量脚本里拦下一处吞异常，反向测试、实现门槛、记录和接手简报都走了真实路径。
- 开发期的日常运行用的是 macOS 测试垫片。垫片模拟 Linux 的进程身份信息，不属于本仓库，不验证 Linux 的信号、pidfd 和进程组行为，所以每一批改动合入前都应在 Linux 上重跑。
- 编码纪律的端到端测试用一段固定脚本扮演 Worker：第一轮写出吞异常的代码和带未定义术语的报告，读到门槛反馈后改正。没有接真实的编程 Agent。反向测试只在不带资源租约的阶段上跑过。
- 评测隔离只验证了管道：用同一用户下的替身脚本测试了 `capture: "stdout"` 和环境变量白名单，没有用真实的 `sudo` 或容器运行。
- `infra run --model` 用假的 Router 测试了选择、回退和额度，没有调用真实的模型服务。
- `discordant_sign` 的 p 值用整数算术计算，测试覆盖 4 胜 5 负（382/512）、无不一致对（1.0）、10:0（1/2¹⁰）、0:10（1.0，不通过）、6:4（不显著）和非 0/1 输入的拒绝。`paired_difference` 的约束极大似然闭式解与直接数值最大化似然逐例对照过，下界与它反演的 score 检验逐例一致；`ratio_bound` 的 t 分位数与公开分位表一致到 5 位小数。三者都没有和统计软件包交叉验证过。
