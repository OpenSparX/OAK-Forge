# Worker 接入协议

Worker 是 manifest argv 对应的前台进程。supervisor 提供目录、临时空间、资源租约和持久 job ID。阶段输出是文件，框架不猜测 stdout 中自然语言是否表示成功。

普通工具不需要 SDK，成功退出并写好所有 outputs 即可。需要消息和命令证据时使用 `oak_forge.worker.WorkerContext`。

## Python API

```python
from oak_forge.worker import WorkerContext

ctx = WorkerContext.from_environment()
ctx.observe({"phase": "begin"})
for message in ctx.pending_steering():
    ctx.observe({"received": message["message_id"]})
    ctx.acknowledge([message["message_id"]])
receipt = ctx.command("build", ["/path/to/compiler", "input.json"])
ctx.output("build_receipt", {"command_receipt": receipt["receipt_path"]})
```

环境接入验证活动 job、候选/attempt、nonce 和继承锁 FD；不根据布尔标记跳过锁。`output` 仅写本阶段声明的 output ID。消息与 ack 进入持久记录。

## 命令证据与恢复

每个命令在 `runtime/jobs/JOB_ID/commands/COMMAND_ID/` 下保存 request.json、stdout.log、stderr.log、receipt.json。请求先落盘；退出码、错误类型、耗时、日志大小和 SHA 在传播失败前持久化。`CommandFailed.receipt` 可定位完整证据，启动失败也保留 stderr。

子工具保持在 job 进程组并继承已验证租约。job supervisor 统一控制 timeout/cancel，SDK 不创建新的 detached session。工具应前台运行并等待自己的子进程，不要在其中启动失去管理的 daemon。

- 新 command ID 执行一次。
- 成功命令再次调用会拒绝；显式 `reuse_success=True` 才核验并读取原回执。
- 同 ID 不同 argv/cwd 拒绝，失败命令不自动重放。
- 有 request 无 receipt 时结果不确定，先调查外部效果。

回执只证明该命令的记录。编译产物、测量文件和远端状态要作为项目 outputs 或另一个身份清单核验。新重试使用新 command ID 和候选/尝试边界。

## 接编程 Agent

将外部 Agent CLI 放入 argv，或写 adapter 通过 `command` 调用。用任务文件和 `context` handoff 提供目标及输入输出合同。真实 CLI flags 由所用 Agent 产品决定，框架不假定统一的 prompt/output 参数。

候选写到指定位置，Evaluator 保留独立实现。执行新源码前创建下一轮冻结计划。Worker 只继承基础白名单和 manifest 中 `env_passthrough` 声明的环境变量，Router Key 始终不继承；外部编程 Agent 使用自己的受控授权配置，不把凭据写入 argv 或 manifest。

Python 以外的工具可由 `examples/command_worker.py --command-id NAME -- TOOL ARG...` 包装。它只保存回执，不生成候选测量，也不将退出 0 变成质量通过。

## v0.3 领域 Worker

在领域项目中，`ctx.handoff()` 提供包含 Infra 任务、假设和上游回执的完整交接。`attempt` 是本阶段的第几次尝试；大于 1 时 `retries` 列出每次重试的原因，候选内重试还带上一轮公开门槛反馈的路径和 SHA。`infra.shared` 和 `infra.parent` 给出共享阶段与父候选的回执身份，消费前按其中的 SHA 核对。把交接内容送给编程 Agent 时可用 `ctx.handoff(brief=True)`。编程阶段生成源码，后续阶段消费已登记的输出。外部工具需要核对上下游产物身份。阶段输出 ID、argv 占位符、原始测量证据和终验约束见 [领域合同](infra-contract.md)。
