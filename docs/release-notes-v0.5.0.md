# OAK-Forge v0.5.0 版本说明

v0.5.0 是业务侧两份评审意见（基于 v0.4.0 和真实的 8B、27B QAT 交付）里列为 P0 的几项。保证不变：冻结的评判侧、先过公开门槛再读留出集、留出集次数上限、交付回执。这些改动没有在智能体实验里检验过。

1. **产物没变就不再测（E_NO_OP）**
   - implement、compile 或 deploy 的工具在 `outputs` 里声明了 `{workspace}/` 下的产物时，候选链路在第一个测量阶段之前多一个框架阶段 `artifact_gate`。它把这次产出的文件和本 Campaign 已经判过的每个候选回执里的同名产物逐字节比较，完全相同就以 `E_NO_OP` 结案，写明 `same_as`（和谁相同）：不跑公开测量，不读留出集，不重试。
   - 默认比较最后一个声明了产物的生产阶段的产物（也就是测量阶段要读的那些）。`task.json` 的 `no_op` 可以写 `{"artifacts": [路径...]}` 指定，或写 `false` 关闭。阶段记录（`implementation.json`、`build.json` 等）从不参与比较。
   - E_NO_OP 不算开发反馈：它什么都没测，`on_failure` 假设仍按之前最后一个真实结论触发。探索不做这项检查。v0.5.0 之前写的目标合同没有列这个阶段，检查对它保持关闭，直到合同的 `stages` 列出 `artifact_gate`。
   - 只比字节。"文件不同但量化码字没变"这类领域意义上的没变，写成项目自己的门槛。
   - 依据：8B 实战里 36 步低学习率 QAT 没有跨过取整阈值，导出的 W4 码字和父本完全相同，整套多基准评测本来要再测一遍父本。

2. **生产侧工具可以登记后热修（`infra hotfix`）**
   - `oak-forge infra hotfix --campaign C --stage implement|compile|deploy --reason 原因 [--rerun]`：把这个阶段工具的输入文件按当前字节重新钉住。之后新规划的候选用修好的工具，它们的 outcome 和交付记录列出生效的热修（`hotfixes`：文件新旧哈希、原因、操作者）。
   - 只有**只被生产侧工具钉住**的文件能热修。评测工具、门槛、资产、Skill 或框架源码也钉住的文件，改了就改变了"怎么判"，仍然要 `infra rebase`。道理和 `infra submit` 一样：保证落在被评判的字节上。
   - 拒绝的情况：还有别的冻结输入变了；coordinator 正在运行；任务声明了编码纪律而改过的文件有违规；共享阶段还没跑完。
   - 打开着的候选是用旧字节规划的：`--rerun` 把它放弃（有记录），并把它的假设以 `原ID-hfN` 重新注册，下一个就跑。
   - 记录在 `hotfixes.json`（附冻结摘要），每次读取都重新核对生产侧边界；手工改记录去放行别的文件会被报告为漂移。只有生产侧工具文件变了时，漂移的拒绝信息和 `next` 直接给出这条命令。

3. **内置 `cuda-gpu` 适配器和 `probe --cuda`**
   - 身份字段：`backend`、`soc_model`（nvidia-smi 报告的产品名，如 `NVIDIA H20`）、`sdk_version`（驱动支持的 CUDA 版本，如 `12.4`）、`compute_capability`（如 `9.0`）。target 写了 `gpu_uuid` 或 `driver_version` 时也逐项核对。
   - inventory 必须报告 `foreign_processes: []`：这张卡上有别的进程就判 `E_PLATFORM`，结论里列出进程。target 写了 `allow_tf32` 时，终验测量必须报告同一个值，否则不算对这个平台的结论。
   - `oak-forge probe --cuda [--gpu 序号或UUID] [--task task.json] --output inventory.json [--require-clean]` 用 nvidia-smi 生成这份 inventory，原始输出另存为证据文件；带 `--task` 时补上 `measurement_source` 和 `protocol_sha256`，inventory 工具可以只写这一条命令。没给 `--gpu` 时用 `CUDA_VISIBLE_DEVICES` 的第一项；`--require-clean` 在卡上有别的进程时退出码为 3，供租约钩子使用。

4. **外部租约钩子（`project.json` 的 `lease_hooks`）**
   - 给资源配 `acquire` / `release` 命令（可选 `renew` 加 `renew_every_s`），job 执行器在每个持有该资源的 job 前后调用：acquire 打印 `{"lease_id": ..., "env": {...}}`（例如分到的 `CUDA_VISIBLE_DEVICES`），退出码 75 表示暂时没有空闲、继续排队，其他非零让 job 失败（`lease_hook_failed`）。
   - release 在 job 进程结束后一定调用；执行器自己死掉、子进程也已不在时，由 `reconcile` 补调。release 和 renew 失败只记事件，不改变 job 的结果。
   - 租约出现在 job 记录、`job.started` 事件和阶段回执（`external_leases`）里，交付时能查到每个阶段跑在哪张卡上。
   - 能在 SSH 断开后存活的远程执行器不在这一版，见评审意见的 P1。

5. **框架自己的源码通过自己的编码纪律检查**
   - 剩下的两处（job 执行器把任何异常转成终态记录、处理异常时停止子进程失败只记 `cleanup_error`）标成了声明过的兜底（`discipline.FRAMEWORK_FALLBACKS`）。`python -m oak_forge.discipline scan --framework src/oak_forge` 结果为 0 处违规，有测试保持。
   - design-overview 里两处过时的说法改正：终验拒绝不再一律关闭调参（有留出集预算且有余量时只花一次读取）；"6 处未标记"已不成立。

6. **单一源码主干**
   - 从 2026-11-16 的快照到 v0.4.2 的历史合成一个 Git 主干，每个版本一个带日期的提交和 tag（`snap-YYYYMMDD`、`v0.4.0`–`v0.4.2`）。此后以这个仓库为准，不再平铺拷贝版本目录。

**升级：** 旧 Campaign 钉住了框架源码，升级后不能续跑。生产侧工具声明了产物时候选链路多一个 `artifact_gate`，解析阶段列表的脚本要知道它；绑定目标合同的项目要用这项检查，就在合同的 `stages` 里列出它。`Kernel.initialize` 新增 `lease_hooks` 参数，用不同钩子创建过的运行时目录会拒绝打开（`lease_hooks_config_immutable`）。
