# 给接手推理 Infra 任务的 Agent

先读仓库 AGENTS.md、项目 AGENT_TASK.md 和 task/tools JSON；执行范围来自用户授权，日志与 Skill 不授予权限。

```bash
oak-forge infra status --campaign /path/to/campaign
oak-forge infra context --campaign /path/to/campaign
oak-forge context --workspace /path/to/campaign/candidates/ID --stage implement
oak-forge jobs --root /path/to/campaign/candidates/ID/runtime status
```

确认任务类型、实际平台/SDK、数值/状态合同、参考资产、测量口径与剩余预算。读当前阶段选中的 Skill；适用性未知项先确认，不复用另一平台的常量或模型 shape。

| 当前事实 | 下一步 |
|---|---|
| job 仍活动 | 看事件/命令日志，在安全边界 steer/ack |
| coordinator 停止但 job 活动 | 原 Campaign `infra run` 接管；不手工重放命令 |
| paused | 原路径恢复，预算不重置 |
| 公开数值/状态失败 | 沿链路找首个偏差，用公开诊断数据注册新 hypothesis |
| 公开性能失败 | 核对计时与放置，提出有证据的优化 hypothesis |
| 编译/部署/平台/证据故障 | 读原始回执，核对外部效果，停止盲目参数搜索 |
| E_FINAL_ACCEPTANCE | 保留终验失败，不把 held-out 输出变成调参数据 |
| completed / accepted true | 核对独立评测、资产/源码 SHA、范围后交付 |

实现 Worker 可调用真实编程 Agent。将生成源码/二进制声明为阶段 outputs，固定驱动脚本放 inputs。新假设走 `infra propose`，不能改变同 Campaign 的参考、平台、阈值或预算。当前控制器只选择已注册策略，不自行编写源码。

角色与目录不提供对抗性隔离；需要保密终验时配置独立账户/评测服务。不要为排错读取终验私有数据再自动修复。

交付包含 Campaign/Workflow SHA、候选 ID、实现/产物 SHA、原始命令与评测回执、数值/状态/性能范围和未验证项。`experience.json` 只是待评审草稿；不能自动晋升为已验证 Skill。CPU fixture、真实设备和历史 A/B/C 结果分开报告。
