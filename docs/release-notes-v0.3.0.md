# OAK-Forge v0.3.0 — Inference Infra Agent framework

本版将产品重心从通用工程 workflow 调整为推理加速、算子开发与编译部署。C2 的持久运行时继续作为执行底座；A 的灵活编程 Worker 与 B 的领域 Skill/合同/诊断方法进入显式领域接口。

- 默认 `init` 生成 QAIRT/HTP V81 项目，实际 SoC、SDK、测量协议和命令未配置时阻止执行。
- 新增三类领域任务、十个领域阶段（编译部署省略实现阶段）、固定任务/参考/验收身份。
- 新增 Skill 适用性 sidecar、阶段上下文和正文/元数据/resources SHA；旧库可通过项目映射接入，未知项不自动使用。
- 新增持久 Campaign、候选预算、公开反馈修复、候选回执与经验草稿。只自动选择已注册策略；终验失败禁止自动调参。
- 真实测量校验 scope/protocol SHA 和原始证据身份。CPU fixture 明确标注验证范围。
- 内置六个领域 Skill，增加领域合同、V81 接入、同事和 Agent 上手说明。

迁移：v0.2 五角色 CPU 项目改用 `init PATH --template cpu-fixture`。原有底层 workflow/Worker SDK 接口保留。冻结运行期间不要原地升级框架或移动输入路径；另建环境/工作区。

边界：不随包分发模型、SDK、设备资产或具体 Gemma 实现；QAIRT 接口仍需项目脚本。协调器不生成源码；编程能力来自接入的真实 Agent。角色不构成 OS 隔离。此版本的发布测试为 CPU/进程协议验证，不宣称新的设备性能或通用 SOTA。

发布验证：Python 3.10/3.12/3.13 的 CI 已通过 54 项单元/集成、8 项进程故障及 13 项上手检查；NEW 的独立 NAS 安装上手检查也通过。额外 NAS 全量重跑的超时/I/O 阻塞保留为未通过记录，见 [验证回执](../evidence/release-validation.json) 与 [恢复边界](recovery.md)。
