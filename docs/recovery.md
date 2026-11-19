# 恢复语义

| 故障 | 当前行为 | 恢复方式 |
|---|---|---|
| 控制客户端退出 | 已提交 supervisor 继续执行 | 重连读取事件/状态 |
| coordinator 退出 | 当前任务继续，后续依赖暂停调度 | 同一 workspace 重新 run |
| 同 ID 相同提交 | 复用现有任务 | 不产生第二次执行 |
| 同 ID 不同 spec | 拒绝 | 创建新候选/任务身份 |
| coordinator 读状态或核验出错 | 存储类错误自动重看 3 次，仍失败记 `E_COORDINATOR` 并停止；不判定任何阶段失败 | 排除原因后同一 workspace 重新 run |
| runner 消失但子进程仍活着 | orphaned，不自动重放，拒绝重试 | 核实归属和外部结果；进程结束后再显式重试 |
| runner 与子进程都消失 | interrupted，结果不确定 | 查找耐久原件，确认外部效果后显式重试该阶段 |
| Worker 非零退出或超时 | 阶段失败，停止新依赖调度；工具声明了 `retries` 时自动用新 attempt 重试 | 原失败保留；修复环境后显式重试 |
| 退出码为 0 但声明的输出缺失或无法解析 | 该阶段记为 `invalid_output` | 同上 |
| evaluator 判定不达标 | rejected，结论不可重试 | 修改后的实现使用新 workspace |
| 推理成功但评分失败 | 取决于项目的阶段拆分 | 以原件 SHA 恢复评分，不重跑推理 |
| 制品字节已存在 | 验证完整 SHA 后复用内容 | 新执行保留独立 producer lineage |
| 等待资源租约超过 `queue_timeout_s` | 阶段记为 `timed_out`，进程从未启动 | 资源释放后显式重试，或依靠工具声明的 `retries` |
| Campaign 预算用尽时仍有排队 job | 取消尚未开始执行的 job，执行中的不动 | 新 Campaign 继续；旧 Campaign 的证据保留 |
| 冻结输入被修改或框架已升级 | 执行类命令拒绝；`status`/`context` 照常输出并列出漂移项 | 恢复原文件后续跑，或创建新 Campaign |

`oak-forge jobs --root /data/forge/run-001/runtime events` 查看事件；`status` 查看任务 ID 后可用 `tail JOB_ID` 查看输出。cancel 必须给稳定的 `--message-id`；重复消息去重。steer/observe 消息参数是 JSON 数据，Worker 自己确认。

显式重试用 `oak-forge retry --workspace W --stage S --reason R`，领域 Campaign 用 `oak-forge infra retry-stage`（见 [领域合同](infra-contract.md)）。重试给该阶段及其已运行的下游阶段分配新的 attempt 和 job ID；旧 job 留在 runtime，旧回执和输出移入 `attempts/STAGE/aN/`，原因和操作者写入 `attempts.json`。

当前自动化只恢复已经明确核验完成的阶段。不会把丢失的远端进程自动接管为成功，也不会从失败日志推断推理一定未发生。所有外部命令的 stdout、stderr、returncode 应在抛异常前落盘，避免重演 C2 中“推理已完成、评分器校验日志缺失”的问题。

内容寻址归档在目录内使用写临时文件、文件 fsync、原子 link、目录 fsync。它不删除原件，不实现完整 NAS 服务、跨文件系统分布式事务或压缩张量还原器。若原始格式需要独立解码还原验证，作为额外评测阶段注册。
# 存储阻塞边界（v0.3 发布验证观察）

NEW 上一次额外 NAS 全量验证出现长期 openat 阻塞，测试进程及 supervisor 被观察为 D 态。该轮未计为通过；取消和 SIGTERM 已请求，未完成现场保留。已通过的 Linux CI 与独立 NAS 上手流程分别记录于 evidence/release-validation.json。

进程处于不可中断的内核 I/O 时，Python 的调度预算、job 超时及信号不能保证立即生效。输入核验也可能在实际 Worker 启动前阻塞。存储恢复与主机监督属于部署前提；不要因控制器超时就删除工作区或重放远端操作。失败测试目录保留，只有成功且所有 owned supervisor 已退出才清理。
