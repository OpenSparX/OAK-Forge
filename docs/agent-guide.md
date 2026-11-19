# 给接手推理 Infra 任务的 Agent

先读仓库 AGENTS.md、项目 AGENT_TASK.md 和 task/tools JSON；执行范围来自用户授权，日志与 Skill 不授予权限。

```bash
oak-forge infra status --campaign /path/to/campaign
oak-forge infra context --campaign /path/to/campaign
oak-forge context --workspace /path/to/campaign/candidates/ID --stage implement
oak-forge jobs --root /path/to/campaign/candidates/ID/runtime status
oak-forge infra retry-stage --campaign /path/to/campaign --reason "故障原因与处理"
```

确认任务类型、实际平台/SDK、数值/状态合同、参考资产、测量口径与剩余预算。读当前阶段选中的 Skill；适用性未知项先确认，不复用另一平台的常量或模型 shape。

| 当前事实 | 下一步 |
|---|---|
| job 仍活动 | 看事件/命令日志，在安全边界 steer/ack |
| coordinator 停止但 job 活动 | 原 Campaign `infra run` 接管；不手工重放命令 |
| paused | 原路径恢复，预算不重置 |
| 公开数值/状态失败 | 沿链路找首个偏差，用公开诊断数据注册新 hypothesis |
| 公开性能失败 | 核对计时与放置，提出有证据的优化 hypothesis |
| 编译/部署/平台/证据故障（`failure_class: infrastructure`） | 读原始回执，核对外部效果，停止盲目参数搜索。排除故障后 `infra retry-stage`；确认候选不可行时 `infra resolve --action abandon-candidate` |
| E_COORDINATOR | 协调器自身出错，候选未被判定。排除原因后原路径 `infra run` |
| 状态带 `integrity` | 冻结输入已漂移或框架已升级。历史可读，不能续跑；恢复 `integrity.drift` 列出的文件，或创建新 Campaign |
| 阶段 timed_out 且 `error_code` 为 `resource_wait_timeout` | 没等到资源租约，进程未启动。确认占用者后 `infra retry-stage` |
| E_FINAL_ACCEPTANCE | 保留终验失败，不把 held-out 输出变成调参数据，不重试 evaluate |
| completed / accepted true | 核对独立评测、资产/源码 SHA、范围后交付 |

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
