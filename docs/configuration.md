# 配置与状态参考

本文列出领域 Campaign 的全部配置字段、命令、目录结构和状态字段。设计思路见 [架构设计说明](design-overview.md)，语义和示例见 [领域合同](infra-contract.md)，底层 manifest 见 [工作流合同](workflow.md)，从 v0.3.0 迁移见 [升级说明](upgrade-notes.md)。

## project.json

| 字段 | 必需 | 含义 |
|---|---|---|
| `schema_version` | 是 | 固定为 1 |
| `skill_roots` | 是 | Skill 目录列表，相对项目根目录 |
| `skill_metadata` | 否 | Skill 名到适用性 sidecar 文件的映射 |
| `resources` | 否 | 资源名到绝对锁文件路径。真实设备的板端阶段必须引用其中的资源 |
| `goal_contract` | 否 | 目标合同文件路径，须位于 Campaign 目录之外 |
| `env_passthrough` | 否 | 所有阶段额外继承的环境变量名，末尾 `*` 匹配前缀 |
| `resource_policy` | 否 | 资源关系 `requires/implies/yields_to`，省略时使用默认的 ADB 设备规则 |
| `lease_hooks` | 否 | 资源名到外部租约钩子：`acquire`、`release` 命令（argv），可选 `renew` + `renew_every_s`、`timeout_s`（默认 60）、`retry_s`（默认 5）。acquire 打印 `{"lease_id", "env"}`，退出码 75 表示暂无空闲、继续排队。见 [领域合同](infra-contract.md) 的“外部租约钩子” |

## task.json

| 字段 | 必需 | 含义 |
|---|---|---|
| `schema_version` / `kind` | 是 | 1；`inference_acceleration`、`operator_development` 或 `compiler_deployment` |
| `goal` | 是 | 任务目标文本 |
| `target` | 是 | `backend/soc_model/sdk_version`，以及适配器 `identity` 要求的其他字段。`connection_label` 只是别名 |
| `adapters` | 否 | 项目声明的平台适配器：`identity`、`equal`、`allowed`、`device_resources` |
| `workload` | 是 | `family/precision/io_contract` |
| `scope` | 是 | `target_device`、`cpu_measured` 或 `cpu_protocol_fixture`，须与适配器一致 |
| `shared_phases` | 否 | 在 Campaign 级只跑一次的阶段，可选 `inventory/reference/profile`。省略时每个候选跑完整链路 |
| `acceptance.gates` | 是 | 终验合同。每项为 `min`/`max`/`equals` 规则 |
| `acceptance.public` | 否 | 公开门槛：`public_quality` 和 `public_performance` 下每项含 `category`，以及可选的 `rule` 或 `calibrate`（`factor`、`floor`、`min_samples`）。公开门槛全过就会去读留出集，所以 `rule` 就是送去终验的门槛：**不得比同名终验门槛宽松**（`min` 不得更低，`max` 不得更高，`equals` 必须相同），否则 `infra plan` 报配置问题。省略 `rule` 即沿用终验门槛。成对门槛在开发数据上算的是同一个统计量，样本对更少、置信界更宽，同一阈值在这里本来就更严 |
| `acceptance.paired` | 否 | 成对门槛：由框架从样本对计算。每项**必须**含 `statistic`，无默认值，见下表 |
| `objective` | 否 | `{"metric": 公开性能门槛名, "direction": "min"或"max"}`，开启择优 |
| `no_op` | 否，默认 true | 生产阶段产物与已判过候选逐字节相同时以 `E_NO_OP` 结案。`false` 关闭；`{"artifacts": [路径]}` 指定比较哪些产物（须是 implement/compile/deploy 工具在 `{workspace}/` 下声明的输出） |
| `interfaces` | 否 | 接口合同列表：`{name, path, role, version?}`，`role` 为 `provides` 或 `requires`。合同里的每条条件必须有规则相同的终验门槛，并在公开门槛里被测到 |
| `upstream` | 否 | 本任务所依赖的其他 Campaign：`{name, campaign, consumes?}`。钉住对方当时交付的候选：它的 outcome、回执，以及回执记录的每个产物的字节；`consumes` 可再列出对方工作区里要读的其他文件（相对路径）。这些字节一变就是漂移，运行被拒；对方交付新候选而旧产物完好时状态里 `stale` 为 true，不拦运行 |
| `predecessor` | 否 | 同一任务此前的 Campaign 目录。它的候选、死路和未关闭记录作为背景带入 |
| `discipline` | 否 | 编码纪律：`fallbacks`（允许的兜底，标识到理由）、`glossary`（术语到解释；省略则不检查术语）、`report`（是否要求变更报告，默认 true）。新建的真实项目默认带空的一份  v0.4.1 新增 `reference_symbols`：任务参考实现的点分名列表（`模块.函数` 或 `模块.*`），候选代码对它的任何使用都判为 `reference_use`；提交审查与 implement 门会跟随本地 import 一起审。 |
| `measurement_protocol` | 是 | 至少含 `workload_identity/latency_scope/memory_scope`，整体 SHA 须出现在测量中 |
| `assets` | 真实设备必需 | `workload/reference/io_contract` 三类清单，每项 `{kind, path, sha256?}` |

`acceptance.paired` 的统计量：

| `statistic` | 用于 | 门槛方向 | 参数 | 判定值 |
|---|---|---|---|---|
| `ratio` | 时延等正数，样本对极差作噪声带 | `min` 或 `max` | `min_pairs`（默认 3）、`noise_floor`（默认 0.015） | 几何均值比乘以 (1 ± 噪声带)。噪声带取样本对比值的极差，**样本对越多门槛越严** |
| `ratio_bound` | 时延等正数 | `min` 或 `max` | `confidence`（必填，0.5 到 1 之间）、`min_pairs` | 对数比均值的单侧 Student-t 置信界。没有真实变化的候选通过 “不更慢” 门槛的概率是 1 − confidence；样本对越多界越紧 |
| `discordant_sign` | 逐项 0/1 对错，要求候选**更好** | 只能 `max`（显著性水平，0 到 1 之间） | `min_pairs` | 单侧精确符号检验的 p 值：在不一致对里候选至少赢这么多的概率。10 负 0 胜得 p = 1 |
| `paired_difference` | 逐项 0/1 对错，要求候选**不比基线差太多** | 只能 `min`（允许的准确率下降，写成 −δ） | `confidence`（必填）、`min_pairs` | 候选减基线的配对准确率差的单侧下置信界（score 检验反演，Nam 1997、Tango 1998）。下界 ≥ −δ 才通过 |

量化交付这类 “准确率不能明显下降” 的终验，用 `paired_difference`，在合同里冻结 δ 和置信水平。双侧检验不能作门槛：它对大幅退化和大幅提升给出同样的 p 值。

`budget` 字段：

| 字段 | 默认 | 含义 |
|---|---|---|
| `max_candidates` | 必填 | 可创建的候选数上限 |
| `wall_seconds` | 必填 | 从 Campaign 创建起算的总时长，离线时间也计入 |
| `stage_timeout_s` | 必填 | 阶段运行超时，工具可用自己的 `timeout_s` 覆盖 |
| `candidate_retries` | 0 | 公开门槛失败后的候选内重试次数，最多 10 |
| `queue_timeout_s` | 无 | 带资源的阶段等待租约的最长时间。超过后该阶段记为 `timed_out`，进程从未启动 |
| `router_calls` | 20 | `infra run --model` 选择候选时的模型调用额度 |
| `holdout_uses` | 无；声明了 `objective` 时必填 | 终验可以读留出集并给出结论的次数（每次通过和每次拒绝都算）。声明了它，终验拒绝只花掉一次读取：还有次数时调参继续（状态 `tuning_open: true`），但拒绝本身不触发任何假设，只有拒绝之后新注册的假设才能运行；没声明时拒绝照旧永久关闭调参。**按项目计数**：同一项目的所有 Campaign 共用一本账（`PROJECT/.oak-forge/holdout-ledger/`），新开 Campaign 不会得到新的次数。用完后不再启动新候选；已有通过的候选时 Campaign 以 `holdout_exhausted: true` 完成，没有时以 `budget_exhausted` + `holdout_exhausted` 停下；`infra start` 拒绝在已用完的项目上新建 Campaign。账目里读不出的条目按用过一次算 |
| `holdout_set` | `"default"` | 这份预算记在哪份留出集名下（1–64 个字母、数字、`.`、`_`、`-`）。换了新的留出数据才改名，改名即得到新的 `holdout_uses` |

测量文件里与上述配置对应的字段：

| 字段 | 出现在 | 含义 |
|---|---|---|
| `pairs` | public_performance、evaluate 等含成对门槛的测量 | `{门槛名: [{"baseline": 数, "candidate": 数}, ...]}`，同一作业内的成对原始样本；`discordant_sign` 和 `paired_difference` 的值是 0/1 或布尔 |
| 平台身份字段 | evaluate 输出，必需 | 适配器 `identity` 列出的字段（至少 `backend`、`soc_model`、`sdk_version`），须与冻结 target 一致。缺失或不一致时不是结论：阶段记为输出无效，可重试，不会被当成拒绝 |
| `self_error` | reference 阶段输出 | `{指标名: [误差, ...]}`，参考实现与自身比较的误差，供 `calibrate` 使用 |
| `evidence` | 真实设备的测量 | `[{path, sha256?}]`，工作区内的原始证据文件 |
| `sources` | implement 输出，声明了 `discipline` 时必需 | 这一轮改动的源文件或目录，相对工作区；没有就写 `[]` |
| `report` | implement 输出，`discipline.report` 不为 false 时必需 | `{"changed": 一句话, "expected": 一句话, "unverified": [未验证事项]}`，每条不超过 400 字符 |

## tools.json

每个阶段一项，键为阶段名。

| 字段 | 必需 | 含义 |
|---|---|---|
| `argv` | 是 | 参数数组，没有隐式 shell |
| `inputs` | 否 | `[{path, sha256?}]`，相对项目根目录。只冻结并交接给本阶段 |
| `outputs` | 否 | 额外声明的产物 `[{id, path}]`，路径在工作区内 |
| `resources` | 否 | 引用 `project.json.resources` 的资源名 |
| `retries` | 否 | 0 到 5。非零退出或超时后自动用新 attempt 重试。`evaluate` 不可设置 |
| `timeout_s` | 否 | 本阶段运行超时 |
| `env_passthrough` | 否 | 本阶段额外继承的环境变量名 |
| `capture` | 否 | 只能是 `"stdout"`：阶段 JSON 取自进程输出最后一行，由 coordinator 写入 |
| `canary` | 否 | 反向测试 `{"argv": [...], "expect": "stderr 里应出现的文字"}`。在本阶段之前运行，工具必须以非零退出码拒绝这份坏输入 |

argv 占位符：

| 占位符 | 替换为 |
|---|---|
| `{python}` | 当前解释器 |
| `{project}` | 项目绝对路径 |
| `{task}` | Campaign 内冻结的 task.json |
| `{workspace}` | 当前阶段所在工作区 |
| `{proposal}` | 当前候选的 proposal.json。共享阶段不可用 |
| `{shared}` | 共享阶段工作区；未启用共享时等于候选工作区 |
| `{parent}` | 父候选工作区；没有父候选时为空串。共享阶段不可用 |
| `{canary}` | 仅用于 `canary.argv`：`工作区/canary/阶段名`，运行前已创建 |
| `{upstream:名字}` | `task.json.upstream` 里该名字的上游所交付候选的工作区 |

## hypotheses.json 与 infra propose

| 字段 | 必需 | 含义 |
|---|---|---|
| `id` | 是 | 唯一，最多 48 字符，不可复用 |
| `hypothesis` / `technique` | 是 | 假设与技术的文字描述。任务声明了 `discipline.glossary` 时，`hypothesis` 里的自造术语必须在术语表里或就地解释，否则拒绝注册 |
| `parameters` | 是 | 对象。不得含 `argv/cwd/env/acceptance/reference/target/resources/tools/budget` |
| `on_failure` | 否 | 触发它的公开失败类别：`E_NUMERICAL/E_STATE/E_PERFORMANCE`。空表示起始假设 |
| `on_accepted` | 否 | 已有候选通过终验后触发。需要 task 配 `objective`，不能与 `on_failure` 同用 |
| `parent` | 否 | 已注册的父候选 ID。必须同时有 `on_failure` 或 `on_accepted` |
| `priority` | 否 | 整数，默认 0，越大越先运行 |
| `rationale` | 否 | 提这个假设的理由，最多 400 字符。出现在 `infra digest` 和 `infra resume` 里；有术语表时同样检查术语 |
| `advances` | 绑定目标时必需 | 推进的需求 ID 列表 |

候选的触发条件：

| 假设类型 | 何时可运行 |
|---|---|
| 起始假设 | 尚无被判定的候选，或此前的候选都已被操作者放弃，且没有候选通过终验 |
| `on_failure`，无 `parent` | 最近一个被判定的候选公开失败，类别在列表内 |
| `on_failure`，有 `parent` | 父候选公开失败，类别在列表内 |
| `on_accepted`，无 `parent` | 已有候选通过终验 |
| `on_accepted`，有 `parent` | 父候选通过终验 |

多个假设同时可运行时，先续跑已经创建了目录的候选，再按 `priority`，最后按注册顺序。`infra run --model` 时由模型在可运行的假设里挑选，出错或额度用尽时回到上述顺序。

## 命令

| 命令 | 作用 |
|---|---|
| `oak-forge init DIR [--kind K] [--fixture]` | 生成领域项目 |
| `oak-forge infra plan --project P` | 校验配置并报告缺项。声明了 `discipline` 时附带 `discipline`：检查过的工具文件、用到的已声明兜底及位置、带反向测试的阶段 |
| `oak-forge infra start --project P --campaign C` | 冻结并创建 Campaign |
| `oak-forge infra run --campaign C [--timeout S] [--detach] [--model M --base-url U]` | 运行或续跑；停下时的输出带 `budget` 和 `next` |
| `oak-forge infra status --campaign C [--since CURSOR]` | 当前状态，带剩余预算 `budget` 和由状态推出的下一步 `next`（`--since` 时只输出唤醒投影）；输入漂移时照常输出并带 `integrity` |
| `oak-forge infra context --campaign C [--brief\|--full]` | 给接手 Agent 的交接 |
| `oak-forge infra digest --campaign C` | 机械生成的轨迹摘要：每个候选每一轮的公开门槛结论、死路清单、未运行的假设 |
| `oak-forge infra resume --campaign C [--max-chars N]` | 接手简报：状态、下一步、试过什么、未关闭的记录，固定结构，大小有上限（默认 6000 字符）。先截短随 Campaign 增长的列表，再把随任务增长的部分（终验门槛表、当前候选的失败门槛、警告）换成计数和指向；状态、下一步和规则从不让位。省略的条数写在 `omitted` 里，`size.floor` 是全部让位后剩下的大小，只要 `--max-chars` 不小于它，简报就不超限 |
| `oak-forge infra note --campaign C --kind K --text T [--candidate ID] [--resolves N ...] [--actor A]` | 追加一条记录（`decision`/`assumption`/`finding`/`question`，最多 400 字符），运行期间也可用 |
| `oak-forge infra propose --campaign C --file F` | 注册新假设，运行期间也可用。框架记下注册时已关闭几个候选、已读过几次留出集（`registry.json` 的 `registered`） |
| `oak-forge infra explore --campaign C (--file F \| --resume NAME) [--until PHASE] [--timeout S]` | 探索：在独立工作区里跑一个假设的开发阶段（同样的冻结工具、公开门槛和编码纪律检查），没有 evaluate，不读留出集。不注册、不占候选预算，不是证据，也不会触发任何假设；结果在 `CAMPAIGN/explore/NNNN-ID/summary.json`，并出现在 `infra digest` 的 `explorations` 和 `infra resume` 的 `explored`。要把它变成候选，用新 ID `infra propose`。`--until` 跑到某一阶段及其门槛为止。coordinator 运行时也可用 |
| `oak-forge infra submit --campaign C --id ID --entry PHASE --file NAME=PATH [--file ...] --hypothesis T [--rationale R] [--technique T] [--advances REQ ...] [--run [--timeout S]] [--actor A]` | 提交框架外做的产物：文件复制进 `CAMPAIGN/submissions/ID/` 并记下 SHA，注册为候选。运行时入口阶段之前的候选阶段（平台阶段除外）不跑，由框架阶段发布存放的副本，之后每个阶段用冻结工具照常跑，公开门槛在前、终验在后。占一个候选名额，排在可运行的假设最前，不等公开失败触发。`--entry` 为 `implement`/`compile`/`deploy`；`--run` 注册后立即运行。细节见 [领域合同](infra-contract.md) 的“框架外做的产物” |
| `oak-forge infra hotfix --campaign C --stage implement\|compile\|deploy --reason R [--rerun] [--actor A]` | 把生产阶段工具的输入文件按当前字节重新钉住并记下原因；之后规划的候选用新字节，outcome 和交付记录列出 `hotfixes`。只限只被生产侧工具钉住的文件；`--rerun` 放弃打开着的候选并以 `ID-hfN` 重新注册它的假设。coordinator 运行时拒绝 |
| `oak-forge probe --cuda [--gpu G] [--task T] --output F [--require-clean]` | 用 nvidia-smi 生成 `cuda-gpu` 的 inventory 测量（身份、显存、卡上其他进程），原始输出存为证据文件；`--require-clean` 在有其他进程时退出码 3 |
| `oak-forge infra rebase --campaign C --out NEW --reason R [--actor A]` | 续跑：用项目当前的文件冻结一个后继 Campaign。旧 Campaign 作为 `predecessor`（背景，不是证据），它注册过的假设全部带过去，公开结果最好的候选排第一个、最先在新输入上重测；留出集账本按项目共用。旧 Campaign 写下 `successor.json`，此后它的状态和拒绝信息都指向后继。coordinator 运行时拒绝 |
| `oak-forge infra retry-stage --campaign C [--stage S] --reason R [--actor A]` | 给停止的阶段一个新 attempt |
| `oak-forge infra resolve --campaign C --action abandon-candidate --reason R [--actor A]` | 放弃因基础设施失败停止的候选 |
| `oak-forge context --workspace W --stage S [--allow-drift]` | 阶段交接；`--allow-drift` 用于查看历史 |
| `oak-forge retry --workspace W --stage S --reason R` | 通用 workflow 的阶段重试，Campaign 工作区不可用 |
| `oak-forge jobs --root W/runtime ...` | 底层 job 的状态、事件、日志、取消与消息 |
| `python -m oak_forge.discipline scan [--task T] 路径...` | 按框架的规则检查源文件，供 Worker 提交前自查。有违规时退出码为 1 |

## Campaign 目录

```text
CAMPAIGN/
  campaign.json  freeze.json  task.json      冻结身份与任务副本
  registry.json  registry-freeze.json        假设注册表
  result.json    coordinator.json            当前状态与协调器记录
  audit.json                                 重试、放弃与候选内重试的审计记录
  notes.json                                 Agent 和 Worker 写的记录，只追加，不是冻结输入
  dependents.json                            建立在本 Campaign 交付物上的其他 Campaign，由它们创建时登记
  experience.json                            已通过候选的经验草稿
  decisions/                                 模型选择候选的记录
  artifacts/                                 outcome 的内容寻址归档
  shared/                                    共享阶段的 workflow 工作区
  hotfixes.json  hotfixes-freeze.json        infra hotfix 的记录（每次读取都重新核对生产侧边界）
  submissions/ID/                            infra submit 存放的只读副本和 submission.json（文件 SHA、入口、来源）
  explore/NNNN-ID/                           infra explore 的工作区与 summary.json
  candidates/ID/
    proposal.json  source.json  workflow.json  freeze.json
    result.json    outcome.json
    receipts/STAGE.json                      当前 attempt 的阶段回执
    attempts.json                            各阶段的 attempt 编号与重试记录
    attempts/STAGE/aN/                       被取代的 attempt：receipt.json 和 outputs/
    runtime/                                 job 数据库、日志与命令回执
    hypothesis.json ... measurements.json    各阶段输出
```

## 状态字段

`infra status` 的 `status`：

| 值 | 含义 |
|---|---|
| `not_started` | 尚未运行 |
| `running` / `paused` | 正在运行；本次调度时间用完或刚登记了重试，原路径 `infra run` 继续 |
| `needs_review` | 停下等待处理，原因见 `failure_class` 和 `category` |
| `completed` | 有候选通过终验 |
| `budget_exhausted` | 预算用尽且没有候选通过终验 |

其他字段：

| 字段 | 含义 |
|---|---|
| `accepted` | true 表示已有候选通过终验；false 表示当前没有；null 表示尚未判定 |
| `accepted_candidate` / `experience` | 交付的候选与其经验草稿路径 |
| `best_candidate` | 迄今最接近目标的已关闭候选及其公开门槛摘要 |
| `active_candidate` / `phase` | 正在处理的候选；`phase: shared` 表示共享阶段 |
| `last_candidate` | 最近关闭的候选 |
| `tuning_open` / `holdout_remaining` | 终验拒绝后仍有留出集次数：调参继续，拒绝之后注册的假设可以运行 |
| `successor` | 本 Campaign 已由 `infra rebase` 续到哪个后继 |
| `failure_class` | `candidate`、`infrastructure`、`coordinator` 或 `final` |
| `category` | 失败类别，见下表 |
| `automatic_replan` | 该失败是否可触发下一个假设 |
| `failed_stages` / `stage_state` | 失败的阶段及其状态 |
| `public_feedback` | 公开门槛反馈文件的路径与 SHA |
| `round` | 候选内第几轮 |
| `retry` / `resolution` | 最近一次阶段重试或放弃的记录 |
| `closed` / `closed_by` | 择优过程中某候选终验不达标，已停止调参 |
| `cancelled_queued` | 预算用尽时取消的排队阶段 |
| `integrity` | 冻结输入发生漂移时出现：`ok: false` 和 `drift` 列表 |
| `framework` | 冻结的框架源码与记录的发布不一致时出现：`release`、`changed`、`absent`、`unlisted`。与 `integrity` 是两回事——输入完好，但判定算术不是已发布的那一版 |
| `budget` | 已用候选数、上限和剩余时长 |
| `coordinator` | 协调器记录的状态与进程是否存活 |
| `resume` | 仅 `status --since` 且 `wake: true` 时出现：取回全部状态的命令 |
| `upstream` | 声明了上游时出现：每个上游钉住的候选、它现在交付的候选、`stale`；读不到时 `reachable: false` |
| `dependents` | 有其他 Campaign 登记依赖本 Campaign 时出现：对方目录、钉住的候选、`stale` |

失败类别：

| 类别 | 归类 | 触发情形 |
|---|---|---|
| `E_NUMERICAL` / `E_STATE` / `E_PERFORMANCE` | candidate | 公开门槛不达标 |
| `E_DISCIPLINE` | candidate | 实现门槛不通过：改动里有未声明的吞异常或兜底，或变更报告缺字段、用了未定义的术语。不触发其他假设；重试额度用完后候选保持打开 |
| `E_CANARY` | infrastructure | 反向测试里工具接受了故意弄坏的输入 |
| `E_COMPILE` / `E_DEPLOYMENT` / `E_TOOL` | infrastructure | compile、deploy 或其他阶段的进程失败、超时、失联，输出或 evidence 缺失 |
| `E_PLATFORM` | infrastructure | inventory 与冻结 target 不一致 |
| `E_MEASUREMENT` | infrastructure | 公开测量缺字段、类型不符、scope 或协议 SHA 不符。终验测量出现这些情况、或没有声明它测的是冻结的平台时，evaluate 阶段记为 `invalid_output`（归类 `E_TOOL`），可重试 |
| `E_COORDINATOR` | coordinator | 协调器读状态或核验出错，没有阶段被判定 |
| `E_FINAL_ACCEPTANCE` | final | 独立 evaluate 给出合格的测量，框架算出的结论不达标。evaluate 非零退出时用同一份计算判定：结论达标则是环境故障，可重试 |
| `E_STALE_GOAL` | 无 | 绑定的目标合同已改版 |

门槛反馈文件（`public_quality_gate.json` 等）：

| 字段 | 含义 |
|---|---|
| `passed` / `category` / `failed_gates` | 结论、失败类别、全部失败的门槛名 |
| `gates` | 每个门槛的规则、判定用的数值和是否通过。成对门槛的数值是悲观端的 `bound` |
| `paired` | 每个成对门槛的 `statistic` 和它算出的量：`ratio` 给 `value`、`noise`、`bound`、`pairs`；`ratio_bound` 另给 `confidence`、`log_spread`；`discordant_sign` 给 `value`（单侧精确 p 值）、`alternative`、`candidate_wins`、`candidate_losses`、`discordant`、`pairs`；`paired_difference` 给 `value`（准确率差的点估计）、`bound`（下置信界）、`confidence`、`candidate_wins`、`candidate_losses`、`pairs` |
| `calibrated` | 每个校准门槛的 `threshold`、`reference_max`、`samples`、`factor`、`floor` |
| `budget` | v0.5.1 起：这次判定花的测量。`pairs` 是用到的每组样本对每一侧有值的行数（成对门槛的那组；同作业晋级时另有 `指标@incumbent`，基线一侧记为 `incumbent`）；`other_job` 是跨作业比较读到的另一个候选存下的样本对（`candidate`、`pairs`）；`measurement_wall_s` 是工具报告的测量秒数；`job_s` 是测量作业在候选运行时里记下的执行秒数（门槛阶段写入）。`records.check_gate` 重算核对；之前的记录没有这个字段 |

实现门槛的反馈文件 `implement_gate.json`：

| 字段 | 含义 |
|---|---|
| `passed` / `category` | 结论；不通过时为 `E_DISCIPLINE` |
| `violations` | 每条有 `rule`。源码类还有 `file`、`line`、`code`；报告类有 `field`，术语类有 `terms` |
| `fallbacks` | 改动里用到的已声明兜底：`file`、`line`、`rule`、`fallback` |
| `files` / `reviewed_sha256` | 检查了哪些文件，以及检查时的 SHA |
| `report` | 这一轮的变更报告 |

反向测试的记录 `阶段名_canary.json`：`phase`、`argv`、`exit_code`、`refused`、`stderr_tail`，写了 `expect` 时还有 `expected_message_seen`。
| `task_sha256` / `measurements_sha256` / `candidate_id` | 反馈绑定的任务、测量文件和候选 |

阶段状态：

| 状态 | 含义 |
|---|---|
| `pending` | 尚未提交 |
| `queued` / `launching` / `waiting_resources` / `running` | 已提交，分别为排队、启动中、等待租约、执行中 |
| `passed` | 成功并已生成回执 |
| `rejected` | evaluator 判定不达标 |
| `invalid_output` | 退出码为 0，但声明的输出缺失或无法解析 |
| `failed` / `timed_out` / `cancelled` | 非零退出；运行超时或等待租约超时；被取消 |
| `interrupted` / `orphaned` | runner 消失，子进程已不在或仍存活，结果不确定 |
| `stale` | 属于已被取代的 attempt |

候选的 `outcome.json`：

| 字段 | 含义 |
|---|---|
| `candidate_id` / `workflow_sha256` | 候选与其冻结计划的身份 |
| `sequence` / `closed_at` | 关闭顺序与时间 |
| `accepted` | 是否通过终验 |
| `category` / `automatic_replan` / `public_feedback` | 未通过时的失败信息 |
| `rounds` | 候选内运行的轮数 |
| `public` | `gates_passed`（通过的公开门槛数，0 到 2）和 `objective`（目标指标的公开测量值 `value` 及其噪声 `noise`） |
| `parent` | 父候选 |
| `same_as` | `E_NO_OP` 时：产物与之逐字节相同、已经判过的候选 |
| `hotfixes` | 这个候选规划时生效的生产侧热修：序号、阶段、原因、操作者、文件新旧哈希 |
| `submitted` | 由 `infra submit` 提交的候选：`{entry}`，入口阶段 |
| `holdout_reads_before` | 声明了 `holdout_uses` 时，给出终验结论之前整个项目已读过几次留出集。大于 0 说明这个候选是在看过此前结论之后选出来的；`infra deliver` 把它写进交付记录的 `oak_forge.holdout` |
| `requirements` | 绑定目标时的需求证据 |
| `failed_stages` / `resolution` | 被操作者放弃时的失败阶段与放弃记录 |
