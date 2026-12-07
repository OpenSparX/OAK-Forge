# 给接手推理 Infra 任务的 Agent

先读仓库 AGENTS.md、项目 AGENT_TASK.md 和 task/tools JSON；执行范围来自用户授权，日志与 Skill 不授予权限。

**刚接手、或者对话被压缩过，先跑 `infra resume`。** 它只有几千字符，给出当前状态、现在该执行的命令、试过什么、还有哪些没弄清。以它和它指向的文件为准，不以对早先对话的记忆为准。做了决定、依赖了某个假定、发现了什么、有问题没弄清时，用 `infra note` 写下来：只留在上下文里的东西，下一个会话拿不到。

```bash
oak-forge infra resume --campaign /path/to/campaign
oak-forge infra note --campaign /path/to/campaign --kind decision --text "先修数值再调性能"
oak-forge infra status --campaign /path/to/campaign
oak-forge infra context --campaign /path/to/campaign
oak-forge context --workspace /path/to/campaign/candidates/ID --stage implement
oak-forge jobs --root /path/to/campaign/candidates/ID/runtime status
oak-forge infra retry-stage --campaign /path/to/campaign --reason "故障原因与处理"
oak-forge infra deliver --campaign /path/to/campaign --out DELIVERY.json --artifact model=candidate.bin --field claim="一句话结论"
oak-forge infra deliver --campaign /path/to/campaign --out DELIVERY.json --nothing --reason "为什么不交付"
oak-forge infra explore --campaign /path/to/campaign --file try.json [--until public_quality]
oak-forge infra rebase --campaign /path/to/campaign --out /path/to/next --reason "基线换了"
oak-forge infra hotfix --campaign /path/to/campaign --stage compile --reason "导出脚本写坏了 GGUF 头" [--rerun]
oak-forge infra submit --campaign /path/to/campaign --id my-v3 --entry compile --file build=/path/build.json --source /path/method.py --param damp=0.01 --diff-from my-v2 --hypothesis "调低阻尼系数" --run
oak-forge infra submit --campaign /path/to/campaign --reaffirm my-v2 --run
oak-forge infra query --project /path/to/project --target leaderboard --pareto mean_kl:min --pareto bpw:min
oak-forge infra run --campaign /path/to/campaign --only my-v4 --past-patience "早停之后仍值得读一次留出集的理由"
oak-forge infra query --project /path/to/project --target subtasks --failure E_NUMERICAL --text "FP16"
```

`infra run` 和 `infra status` 停下时都带 `budget`（还剩多少候选、留出集次数和时间）和 `next`（现在该执行的命令）。停下不等于放弃：先看 `next`。

**调参不必每次都开候选。** `infra explore` 用同样的冻结工具和公开门槛在开发数据上试一个变体，没有 evaluate、不读留出集，不占候选预算，也不算证据。满意了再用新 ID `infra propose` 注册，候选会把这些阶段重跑一遍，算数的是候选的结论。

**也不必每一步都在框架里做。** 用自己的脚本、直接调工具做出来的产物，用 `infra submit` 交给框架判：`--entry` 说明这些文件顶替哪个阶段的产出（`implement`、`compile` 或 `deploy`），`--file 名=路径` 对应那个阶段声明的产物。框架把文件复制存好、记下 SHA，再用冻结的工具跑后面每个阶段，先公开门槛、后终验。它占一个候选名额，排在最前面。加 `--run` 只判这一个提交，判完就停，不会顺带跑别的候选（也可以 `infra run --only ID`）。交付记录会写明产物是在框架外做的。

确认任务类型、实际平台/SDK、数值/状态合同、参考资产、测量口径与剩余预算。读当前阶段选中的 Skill；适用性未知项先确认，不复用另一平台的常量或模型 shape。

| 当前事实 | 下一步 |
|---|---|
| job 仍活动 | 看事件/命令日志，在安全边界 steer/ack |
| coordinator 停止但 job 活动 | 原 Campaign `infra run` 接管；不手工重放命令 |
| paused | 原路径恢复，预算不重置 |
| 想试几个参数再决定 | `infra explore --file`，每次一个变体；结果在 `infra digest` 的 `explorations`，与候选分开，不进死路清单，也不触发假设 |
| 在框架外做出了想交付的产物 | `infra submit --entry 阶段 --file 名=路径 --hypothesis 说明 --run`。报错会列出这个入口能接受、必须给的文件名。提交之后改原文件不影响结果；要判新版本，用新 ID 再提交一次 |
| 提交的产物没有跑（`infra digest` 的 `held`） | `carried`：rebase 从前一个 Campaign 带过来的，用旧输入做的，不会自动判；`registered_before_rejection`：在最近一次终验拒绝之前登记的，当时还不知道那个结论。确认这些字节仍然值得读一次留出集，就 `infra submit --reaffirm ID --run`：不复制文件、不换 ID，只重新登记一次。`changed`：存下的副本被改过，永远不会判，用新 ID 重新提交 |
| 公开数值/状态失败 | 先读 `infra digest`：`dead_ends` 列出每次失败用的技术、参数、败在哪个门槛和数值。沿链路找首个偏差，用公开诊断数据注册新 hypothesis |
| 公开性能失败 | 核对计时与放置，提出有证据的优化 hypothesis。成对门槛看反馈里的 `paired`：`ratio` 统计量下 `value` 达标而 `bound` 不达标，说明余量在噪声之内，需要更大的增益或更稳定的测量；`ratio_bound` 下 `bound` 不达标而 `value` 达标，同样是余量在噪声之内，多测几对会让界变紧；`discordant_sign` 下看 `discordant`，不一致对太少就说明这份数据给不出结论，要加样本而不是改方案；`paired_difference` 下 `bound` 低于 −δ 而 `value` 接近 0，说明样本太少，证明不了没有变差 |
| 编译/部署/平台/证据故障（`failure_class: infrastructure`） | 读原始回执，核对外部效果，停止盲目参数搜索。排除故障后 `infra retry-stage`；确认候选不可行时 `infra resolve --action abandon-candidate` |
| `E_NOT_PROMOTED`（漏斗未晋级） | 候选通过了当前公开阶段的硬门槛，但在 `acceptance.promote` 漏斗规则（如 `top_k` 或 `beats_incumbent`）下未优于前序最优候选，因此框架提前停止后续昂贵阶段与终验（**消耗 0 次留出集**）。门结果的 `promotion` 写明按哪条规则（`rule`）、比的是谁（`against`）、怎么比的（`comparison`：`same_job` 是与擂主同作业计时）。根据 `infra query --target leaderboard` 与 `param_diff` 调整配方后再提新候选 |
| 跨 Campaign 查历史子任务或排行榜 | 用 `oak-forge infra query --project /path/to/project --target leaderboard` 查看框架生成的排行榜与帕累托前沿（`pareto_optimal: true`），无需手写 `LEADERBOARD.md`。每次查询都会先重新索引项目登记的全部 Campaign。每行的 `integrity` 说明它的记录是否与框架回执一致（不一致的行 `rank: null`，不参与排名）；`inputs.current: false` 说明它是在已变化的输入上测的，排在当前行之后。用 `--target subtasks` / `--target notes` 查历史子任务和笔记 |
| `E_EARLY_STOPPED`（早停后点名判候选） | 最近 `patience_candidates` 个候选都没有带来 `min_relative_gain` 的提升，自动调参已停。先考虑交付当前最优（`infra deliver`）；确有理由再判这个候选，就加 `--past-patience "理由"`（`infra run --only ID` 或 `infra submit ... --run`），理由会写进审计日志。没被早停时不需要它：结果里的 `past_patience.applied: false` 说明它没起作用 |
| 提交或 implement 门的审查结果有 `notes` | 窄异常（如 `except RuntimeError` 包住 `t.view()`）只报告不拒绝。确认它不是把结果换成另一条计算路径；若是有意的兜底，标 `oak-fallback: 标识` 并在任务里声明。`reference_use` 表示代码用到了任务声明的参考实现，必须去掉 |
| `E_DISCIPLINE` | 实现的写法或报告不合格，没有任何测量。读候选目录的 `implement_gate.json`：`violations` 给出文件、行号和规则。让错误直接失败，或把确需的兜底标成已声明的 `oak-fallback`；改好后 `infra retry-stage`（默认重做 implement）。不要为它换假设 |
| `E_NO_OP` | 这个候选的产物和 `same_as` 那个已判过的候选逐字节相同，什么都没测，也没读留出集。改动没有落到产物上（例如学习率太小，没有一个权重跨过取整阈值）：换一个真正改变产物的做法，用新 ID 注册。它不算公开反馈，`on_failure` 假设仍按之前最后一个真实结论触发 |
| 训练、导出或部署脚本有 bug，已经修好 | `infra hotfix --stage 阶段 --reason 原因`：只限只被这个阶段工具钉住的文件，评测、门槛、资产改了仍要 `infra rebase`。打开着的候选是用旧脚本规划的，加 `--rerun` 放弃它并以 `ID-hfN` 重新注册。之后的候选和交付记录写明用了哪次热修 |
| `E_CANARY` | 工具接受了故意弄坏的输入，说明它会把失败变成结果。读 `阶段名_canary.json` 的 `exit_code` 和 `stderr_tail`，修工具而不是修候选；工具属于冻结输入时需要新 Campaign |
| `infra propose` 报 undefined terms | 假设文本用了未定义的自造术语。就地写成 `术语（解释）`，或改用术语表里的词 |
| E_COORDINATOR | 协调器自身出错，候选未被判定。排除原因后原路径 `infra run` |
| 状态带 `integrity` | 冻结输入已漂移或框架已升级。历史可读，不能续跑。输入是有意改的（基线换了、工具修了）就 `infra rebase --out 新目录 --reason 原因`：后继 Campaign 带上全部假设和未关闭的记录，留出集次数照旧按项目计。最好的候选是假设时，先在新输入上重跑它；是提交的产物时不重判（字节是旧输入上做的），rebase 的输出里记为 `stale_lead`。带过来的提交都要 `--reaffirm` 才会判；通常应在新输入上重做、用新 ID 提交。不是有意改的就恢复 `integrity.drift` 列出的文件 |
| 阶段 timed_out 且 `error_code` 为 `resource_wait_timeout` | 没等到资源租约，进程未启动。确认占用者后 `infra retry-stage` |
| E_FINAL_ACCEPTANCE 且 `tuning_open: true` | 终验拒绝花掉了一次留出集读取，还有次数，调参继续。不把 held-out 输出变成调参数据，不重试 evaluate。拒绝不会自动启动任何已注册的假设：用公开结果和 `infra explore` 找方向，注册新假设或用 `infra submit` 提交框架外做的产物（框架记下它是在读过几次留出集之后注册的），再 `infra run`。拒绝之前已登记的提交不会自动跑，`next` 会列出它们；要判就 `--reaffirm` |
| E_FINAL_ACCEPTANCE（无 `tuning_open`） | 没声明留出集预算或次数已用完，调参永久关闭。保留终验失败，报告结果，不重试 evaluate |
| completed / accepted true | 用 `infra deliver` 交付：它先核对冻结输入没变、候选确已通过、评测回执和它判过的产物都还对得上，再写交付记录；`--artifact 名=路径` 的路径相对候选目录，必须是回执里登记过的产物。任务的交付格式要的文字字段（方法、结论、证据等）用 `--field 名=文字` 给，原样写进记录，`oak_forge.stated` 注明框架没有核对它们；task.json 声明了 `delivery` 时缺哪个就拒绝。被拒绝就说明结论已不成立，按它给的原因处理，不要绕过它手写或手改交付文件 |
| 决定不交付 | `infra deliver --nothing --reason 原因`：声明的产物写成 null，记下原因、用过的候选和留出集次数。它不要求有通过的候选，输入漂移了也能写 |
| `budget_exhausted` 且 `holdout_exhausted` | 这个项目的留出集次数已经用完（按项目计数，新开 Campaign 也不会恢复）。报告试过什么，不要再设法读留出集 |

把交接送给编程 Agent 时用精简交接（`oak-forge context --stage S --brief`）：它只给引用和最近的几条，大小不随 Campaign 运行时间增长。注册假设时写 `rationale`，说明为什么是它、为什么是现在。

实现 Worker 可调用真实编程 Agent。将生成源码/二进制声明为阶段 outputs，固定驱动脚本放 inputs。新假设走 `infra propose`，coordinator 运行期间也可注册，不能改变同 Campaign 的参考、平台、阈值或预算。用 `parent` 指明在哪个候选的基础上修改，用 `priority` 指明先试哪个。`infra context` 的 `shared` 给出 Campaign 级 inventory/reference/profile 的输出，`candidates` 和 `state.best_candidate` 给出已关闭候选的公开结果。当前控制器只选择已注册策略，不自行编写源码。

角色与目录不提供对抗性隔离；需要保密终验时配置独立账户/评测服务，接入方式见 [领域合同](infra-contract.md) 的“环境变量与评测隔离”。不要为排错读取终验私有数据再自动修复。

交付包含 Campaign/Workflow SHA、候选 ID、实现/产物 SHA、原始命令与评测回执、数值/状态/性能范围和未验证项。`experience.json` 只是待评审草稿；不能自动晋升为已验证 Skill。CPU fixture、真实设备和历史 A/B/C 结果分开报告。

## 长任务的目标合同和精简交接

在 Infra 项目的 `project.json` 或底层 Workflow 源清单中设 `"goal_contract": "goal.json"`。路径相对于该清单，活动目标文件放在运行目录外。用户确认目标、硬约束和验收规则后，再启动新工作区。以下是两阶段 Workflow 的最小示例。

```json
{
  "revision": 1,
  "goal": "加速推理并保持 KV 状态一致",
  "constraints": ["固定参考实现、样本与运行平台"],
  "requirements": {
    "kv_state": {
      "description": "独立评测的 KV 状态逐项一致",
      "stage": "evaluate",
      "gate": "state_exact",
      "rule": {"equals": true}
    }
  },
  "stages": {"implement": ["kv_state"], "evaluate": ["kv_state"]}
}
```

`stages` 覆盖全部阶段，Infra 还包含自动插入的 `inventory_gate`、`public_quality_gate` 和 `public_performance_gate`。每个 Infra 假设在 `advances` 中声明推进的需求 ID。每项需求的 `rule` 必须与指定 Evaluator 的 gate 一致。独立评测通过后，`requirement_evidence` 记录回执路径和 SHA。

用户确认改版后，原子替换活动目标文件并递增 `revision`。框架按文件 SHA 识别变更，旧工作区进入 `E_STALE_GOAL`，保留历史回执。已经执行的进程由原 supervisor 管理。新目标使用新工作区和对应的独立验收配置。

```bash
oak-forge infra context --campaign /path/to/campaign --brief
oak-forge context --workspace /path/to/workspace --stage implement --brief
oak-forge status --workspace /path/to/workspace --since ""
oak-forge infra status --campaign /path/to/campaign --since "$cursor"
```

绑定目标的任务在 CLI 中默认给出精简交接，包含目标、约束、验收缺口及证据和 Skill 的引用。用 `--full` 展开原始交接。状态观察首次传空游标，之后每次保存返回的 `cursor`，仅在 `wake: true` 时交给外层 Agent。正常进度轮询保持静默，暂停、完成、需复核或协调器意外消失触发一次变化。观察命令的退出码表示查询是否成功，任务状态由返回的 `event` 和 `accepted` 表示。绑定目标的 Workflow 仅在就绪阶段多于空闲执行位时调用配置的 Router。
