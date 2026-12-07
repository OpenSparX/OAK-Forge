# OAK-Forge v0.4.2 版本说明

v0.4.2 是 v0.4.1 多轮智能体实验（技术报告 Q12，报告仓库的 `experiments/agent_v041`）指出的四处改动，不增加新的治理环节。

1. **Triton 启动次数在启动器上计数**
   - v0.4.1 的 `probes.triton_launches` 只包装 `JITFunction.run`。内核把编译好的句柄缓存下来再调用（`compiled[grid]` 返回的函数、`compiled.run`）时计数为 0，`kernel_launches_min` 会把一个确实跑在 Triton 上的内核判为没有启动。实验的两次校准试点就是这样写的。
   - 现在包装当前驱动启动器类（`driver.active.launcher_cls`）的 `__call__`，两条路径都经过它。包装在类上，所以探针开始之前建好的启动器（预热时编译的内核）也计数；`warmup=True` 只编译不启动，不计数。
   - 没有 `launcher_cls` 的 Triton（3.0 之前）或没有可用驱动时直接报错，不报 0。实验自己的终评脚本早已在启动器上计数，框架这次跟上。

2. **晋级默认在同一个作业里对擂主计时**
   - `beats_incumbent`、方向 `min`、指标是成对 `ratio` / `ratio_bound` 门：不写 `paired_with_incumbent` 就按 `true` 处理，写 `false` 才跨作业比较。此时该阶段的工具必须接收 `{incumbent}` 并上报 `pairs[指标@incumbent]`，否则 `infra plan` 列出配置问题，并写明两条出路。
   - 依据：作业之间负载会把测得的比值挪得比要判的增益还大。独占 GPU 上同一内核的公开比值在不同作业间是 0.048–0.098；共享 GPU 上 v0.4.1 默认的跨作业 Welch 比较把完全相同的内核判为更快，最多 21%（负载切换时 56–68%），同作业计时在 2% 裕度下 240 次 0 次；多轮实验里 v0.4.0 的跨作业比较晋级了 4 个其实没变快的挑战者，同作业计时 31 次判定 0 次。
   - 仍跨作业比较的规则（所有 `top_k`，以及其他指标上或显式关闭的 `beats_incumbent`）由 `infra plan` 在 `cross_job_promotion` 里列出。候选阶段排好之后才有擂主被接受时，这个候选改为跨作业比较，记录里写明 `same_job_unavailable`。

3. **提前给的 `--past-patience` 会告诉你没起作用**
   - 耐心没耗尽时带 `--past-patience`，以前什么都不改变，也什么都不说；实验里有 3 个 Agent 这样用过。
   - 现在 `infra run --only` 和 `infra submit --run` 的结果带 `past_patience: {applied: false, reason}`，审计日志记 `past_patience_unused`；早停之后放行时结果带 `past_patience: {applied: true, early_stop_reason}`。

4. **每条晋级记录写明规则和依据**
   - `rule`（`top_k` 或 `beats_incumbent`）和 `basis`：`compared`（比较的证据在记录里）、`no_incumbent`（还没有被接受的候选）、`fewer_than_top_k`（附 `passed_before`）。两条规则都声明时，`top_k` 的结果放在 `top_k_check`。
   - v0.4.0 不论候选是比赢了还是根本没有可比的对象，都只写 `{"promoted": true, "value": v}`，实验的收集器因此漏掉了它全部 6 次晋级；v0.4.1 给比赢的情况加了证据，其余情况仍是空的。

**升级：** 带上述晋级规则、工具却不接收 `{incumbent}` 的任务，现在会报配置问题。给工具加 `{incumbent}` 并对它计时，或写 `paired_with_incumbent: false`。旧 Campaign 钉住了框架源码，升级后不能续跑，这一点不变。
