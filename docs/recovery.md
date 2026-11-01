# 恢复语义

| 故障 | 当前行为 | 恢复方式 |
|---|---|---|
| 控制客户端退出 | 已提交 supervisor 继续执行 | 重连读取事件/状态 |
| coordinator 退出 | 当前任务继续，后续依赖暂停调度 | 同一 workspace 重新 run |
| 同 ID 相同提交 | 复用现有任务 | 不产生第二次执行 |
| 同 ID 不同 spec | 拒绝 | 创建新候选/任务身份 |
| runner 消失但子进程仍活着 | orphaned，不自动重放 | 核实归属和外部结果后制定恢复任务 |
| runner 与子进程都消失 | interrupted，结果不确定 | 查找耐久原件，明确恢复阶段 |
| Worker 非零退出 | 阶段失败，停止新依赖调度 | 原失败保留，新 workspace/attempt 修复 |
| 推理成功但评分失败 | 取决于项目的阶段拆分 | 以原件 SHA 恢复评分，不重跑推理 |
| 制品字节已存在 | 验证完整 SHA 后复用内容 | 新执行保留独立 producer lineage |

`oak-forge jobs --root /data/forge/run-001/runtime events` 查看事件；`status` 查看任务 ID 后可用 `tail JOB_ID` 查看输出。cancel 必须给稳定的 `--message-id`；重复消息去重。steer/observe 消息参数是 JSON 数据，Worker 自己确认。

当前自动化只恢复已经明确核验完成的阶段。不会把丢失的远端进程自动接管为成功，也不会从失败日志推断推理一定未发生。所有外部命令的 stdout、stderr、returncode 应在抛异常前落盘，避免重演 C2 中“推理已完成、评分器校验日志缺失”的问题。

内容寻址归档在目录内使用写临时文件、文件 fsync、原子 link、目录 fsync。它不删除原件，不实现完整 NAS 服务、跨文件系统分布式事务或压缩张量还原器。若原始格式需要独立解码还原验证，作为额外评测阶段注册。
