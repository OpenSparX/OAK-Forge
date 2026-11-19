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

## task.json

| 字段 | 必需 | 含义 |
|---|---|---|
| `schema_version` / `kind` | 是 | 1；`inference_acceleration`、`operator_development` 或 `compiler_deployment` |
| `goal` | 是 | 任务目标文本 |
| `target` | 是 | `backend/soc_model/sdk_version`，以及适配器 `identity` 要求的其他字段。`connection_label` 只是别名 |
| `adapters` | 否 | 项目声明的平台适配器：`identity`、`equal`、`allowed`、`device_resources` |
| `workload` | 是 | `family/precision/io_contract` |
| `scope` | 是 | `target_device` 或 `cpu_protocol_fixture`，须与适配器一致 |
| `shared_phases` | 否 | 在 Campaign 级只跑一次的阶段，可选 `inventory/reference/profile`。省略时每个候选跑完整链路 |
| `acceptance.gates` | 是 | 终验合同。每项为 `min`/`max`/`equals` 规则 |
| `acceptance.public` | 否 | 公开门槛：`public_quality` 和 `public_performance` 下每项含 `category` 和可选 `rule` |
| `objective` | 否 | `{"metric": 公开性能门槛名, "direction": "min"或"max"}`，开启择优 |
| `measurement_protocol` | 是 | 至少含 `workload_identity/latency_scope/memory_scope`，整体 SHA 须出现在测量中 |
| `assets` | 真实设备必需 | `workload/reference/io_contract` 三类清单，每项 `{kind, path, sha256?}` |

`budget` 字段：

| 字段 | 默认 | 含义 |
|---|---|---|
| `max_candidates` | 必填 | 可创建的候选数上限 |
| `wall_seconds` | 必填 | 从 Campaign 创建起算的总时长，离线时间也计入 |
| `stage_timeout_s` | 必填 | 阶段运行超时，工具可用自己的 `timeout_s` 覆盖 |
| `candidate_retries` | 0 | 公开门槛失败后的候选内重试次数，最多 10 |
| `queue_timeout_s` | 无 | 带资源的阶段等待租约的最长时间。超过后该阶段记为 `timed_out`，进程从未启动 |
| `router_calls` | 20 | `infra run --model` 选择候选时的模型调用额度 |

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

## hypotheses.json 与 infra propose

| 字段 | 必需 | 含义 |
|---|---|---|
| `id` | 是 | 唯一，最多 48 字符，不可复用 |
| `hypothesis` / `technique` | 是 | 假设与技术的文字描述 |
| `parameters` | 是 | 对象。不得含 `argv/cwd/env/acceptance/reference/target/resources/tools/budget` |
| `on_failure` | 否 | 触发它的公开失败类别：`E_NUMERICAL/E_STATE/E_PERFORMANCE`。空表示起始假设 |
| `on_accepted` | 否 | 已有候选通过终验后触发。需要 task 配 `objective`，不能与 `on_failure` 同用 |
| `parent` | 否 | 已注册的父候选 ID。必须同时有 `on_failure` 或 `on_accepted` |
| `priority` | 否 | 整数，默认 0，越大越先运行 |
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
| `oak-forge infra plan --project P` | 校验配置并报告缺项 |
| `oak-forge infra start --project P --campaign C` | 冻结并创建 Campaign |
| `oak-forge infra run --campaign C [--timeout S] [--detach] [--model M --base-url U]` | 运行或续跑 |
| `oak-forge infra status --campaign C [--since CURSOR]` | 当前状态；输入漂移时照常输出并带 `integrity` |
| `oak-forge infra context --campaign C [--brief\|--full]` | 给接手 Agent 的交接 |
| `oak-forge infra propose --campaign C --file F` | 注册新假设，运行期间也可用 |
| `oak-forge infra retry-stage --campaign C [--stage S] --reason R [--actor A]` | 给停止的阶段一个新 attempt |
| `oak-forge infra resolve --campaign C --action abandon-candidate --reason R [--actor A]` | 放弃因基础设施失败停止的候选 |
| `oak-forge context --workspace W --stage S [--allow-drift]` | 阶段交接；`--allow-drift` 用于查看历史 |
| `oak-forge retry --workspace W --stage S --reason R` | 通用 workflow 的阶段重试，Campaign 工作区不可用 |
| `oak-forge jobs --root W/runtime ...` | 底层 job 的状态、事件、日志、取消与消息 |

## Campaign 目录

```text
CAMPAIGN/
  campaign.json  freeze.json  task.json      冻结身份与任务副本
  registry.json  registry-freeze.json        假设注册表
  result.json    coordinator.json            当前状态与协调器记录
  audit.json                                 重试、放弃与候选内重试的审计记录
  experience.json                            已通过候选的经验草稿
  decisions/                                 模型选择候选的记录
  artifacts/                                 outcome 的内容寻址归档
  shared/                                    共享阶段的 workflow 工作区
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
| `budget` | 已用候选数、上限和剩余时长 |
| `coordinator` | 协调器记录的状态与进程是否存活 |

失败类别：

| 类别 | 归类 | 触发情形 |
|---|---|---|
| `E_NUMERICAL` / `E_STATE` / `E_PERFORMANCE` | candidate | 公开门槛不达标 |
| `E_COMPILE` / `E_DEPLOYMENT` / `E_TOOL` | infrastructure | compile、deploy 或其他阶段的进程失败、超时、失联，输出或 evidence 缺失 |
| `E_PLATFORM` | infrastructure | inventory 与冻结 target 不一致 |
| `E_MEASUREMENT` | infrastructure | 公开测量缺字段、类型不符、scope 或协议 SHA 不符 |
| `E_COORDINATOR` | coordinator | 协调器读状态或核验出错，没有阶段被判定 |
| `E_FINAL_ACCEPTANCE` | final | 独立 evaluate 给出不达标结论 |
| `E_STALE_GOAL` | 无 | 绑定的目标合同已改版 |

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
| `public` | `gates_passed`（通过的公开门槛数，0 到 2）和 `objective`（目标指标的公开测量值） |
| `parent` | 父候选 |
| `requirements` | 绑定目标时的需求证据 |
| `failed_stages` / `resolution` | 被操作者放弃时的失败阶段与放弃记录 |
