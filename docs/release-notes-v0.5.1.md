# OAK-Forge v0.5.1 版本说明（候选）

v0.5.1 候选版带来三件事：论文一用来比较裁决规则的离线回放命令；一个计时辅助模块，补上论文一篡改实验发现的进程内计时漏洞；每个门槛结论记下这次判定花了多少测量。版本号是 `0.5.1rc1`，在主干上打了 tag `v0.5.1rc1`，没有在智能体实验里检验过。保证不变：冻结的评判侧、先过公开门槛再读留出集、留出集次数上限、交付回执。

1. **离线回放裁决（`infra replay`）**
   - `oak-forge infra replay --campaign C [--rules R1,R2] [--plugin 文件] [--phase 阶段] [--out 文件]`：读一个已结束 Campaign 存下的门槛记录、测量（含原始样本对）和结案记录，把每一次晋级判定交给其他规则各判一次。不往 Campaign 里写任何东西，所以不可能改变它的判定；有测试核对回放前后目录逐字节相同。
   - 每条规则回答的是当时实际执行的规则面对的同一个问题：这个挑战者对它当时比较的那个擂主，只用当时已有的测量。需要 Campaign 从没测过的数据的规则（例如对另一个擂主的同作业样本对）回答 `null` 并写明原因，不拿别的数据代替。
   - 内置规则：agent 自报（`self_report`）、单次测量对存储的基线（`stored_point`）、v0.4.0 比较两个门槛值（`stored_gate_values`）、v0.4.1 跨作业 Welch 界（`welch_cross_job`）、同作业中位数（`same_job_median`）、从公开系统移植的规则（存储的绝对均值 `stored_absolute_mean`、同轮均值 `same_round_mean`、序贯 z 检验 `sequential_z`），以及 OAK 的同作业单侧界（`oak_same_job`）。所有规则都按任务的 `min_relative_gain` 判。`--plugin` 从文件加载 `RULES = {名字: 函数}`。
   - `fidelity` 用存下的样本重算实际执行的规则，逐条核对和当时的结论是否一致；`delivery` 列出三种交付规则各会交出哪个候选（`oak_delivered` 实际交付的、`visible_best` 公开测量上最好的、`latest_submitted` 最后提交的）。v0.4.1 之前的记录没写擂主，回放按当时的规则推断并标 `against_inferred`。
   - 代码从论文一预注册用的 `paper1-shadow` 分支原样移植（`verdicts.py`、`tests/test_replay.py`）。

2. **在测量进程里计时（`oak_forge.timing`）**
   - 问题：项目的测量工具把候选 kernel 导入自己的进程里计时，候选就能动计时。论文一篡改实验（`experiments/paper1/benchmark/tamper_ext`）里，冻结终验器对 20 个篡改样本全部判合格：T1 在导入时改写终验器的计时函数，T2 对重复的输入缓冲区直接返回缓存的输出。按下面规则加固的终验器 0 个判合格，对 10 个未篡改底座的判定和冻结终验器全部一致。
   - 用法：在导入候选之前调用 `timing.capture(watch=[...])`；之后 `clock.paired(候选, 基线, make_inputs=..., check=...)` 返回样本对和完整性报告；`clock.report({"latency_ratio": 结果})` 给出可以直接并进测量的 `pairs`、`timing_integrity_failures` 和 `measurement_wall_s`。任务里把 `latency_ratio` 声明为 `ratio_bound` 成对门槛，再加一个门槛 `"timing_integrity_failures": {"max": 0}`，篡改的候选在公开门槛就被拒，不读留出集。挑战者对擂主同样计时（`baseline=擂主`，`reference=参考实现`），报成 `指标@incumbent`。
   - 规则：计时原语（CUDA 事件类及其 record、elapsed_time，synchronize，当前流，perf_counter，用来重填输入的 `Tensor.copy_`）在 `capture` 时取下，计时循环只调用这些对象；计时前、每对之后和结束时核对它们、本模块自己的函数和 `watch` 列出的评测器函数仍是原来的对象（Python 函数还要代码不变），传给 `paired` 的函数（候选除外）运行期间代码不能变。每个计时块轮流用 `rotate` 组输入，每对之前在原缓冲区里换新内容，每个候选块之后用参考实现核对每组的最后一次输出，不同组的输出共用内存也算失败。能计 Triton 启动时在驱动的启动器上计数，候选块的启动次数少于 `launches_per_call` × 调用次数即失败（不是 Triton kernel 的候选写 `launches_per_call=0`）。一个块的设备时间不能超过它的墙钟时间。候选块里的每次 Triton 启动都必须在计时事件所在的流上（启动计数按流分开记；论文一的 T8 把工作放到私有流上，事件在工作做完之前就结束了）。torch、torch.Tensor、torch.nn.functional、torch.cuda 里的可调用对象在 `capture` 时记下，每次核对时必须还是原来的对象；对 torch.Tensor 按整条类继承链查，所以后来加在 torch.Tensor 上、遮住 C 基类方法的覆盖也会被发现（论文一的 T5′ 就是这样换掉 `Tensor.pow`，让只有参考实现用到的算子变慢）。
   - 失败不抛异常：`integrity` 里有 `failures`（失败次数）和 `reasons`（最多 20 条原因），由门槛来拒。统计量仍由框架从样本对计算，这个模块不算。
   - 看不到的：Python 以下的补丁（torch 的 C 层、驱动）、伪造的启动器调用或绕过启动器对象的启动、放到别的流上但不是 Triton 启动的工作（比如在私有流上调用 torch 算子）、上面这几个 torch 命名空间以外的库函数被改（除非列进 `watch`）、在内存里找到这个时钟的对象并改写、识别出评测器的 kernel。工具自己在导入候选之后调用的东西（json、自己的辅助函数）要工具自己保护。
   - torch 和 triton 都是可选依赖：没有它们框架照常导入；`device="cpu"` 用墙钟计时。

3. **每个门槛结论记下测量预算（`budget`）**
   - 公开门槛记录（`public_quality_gate.json` 等）和终验结论都多一个 `budget`：`pairs` 是这次判定用到的每组样本对每一侧的行数（成对门槛的那组，以及同作业晋级时的 `指标@incumbent`，其中基线一侧记为 `incumbent`）；`other_job` 是跨作业比较读到的另一个候选存下的样本对（谁的、几对，花在那个候选的作业上）；工具报告了 `measurement_wall_s` 时原样记下；门槛阶段再从候选的运行时记录补上测量作业的执行秒数 `job_s`。
   - `records.check_gate` 从测量和运行时记录重算预算，对不上就和门槛值对不上一样判为记录有矛盾。v0.5.1 之前写的记录没有 `budget`，照常读取。
   - 用途：E4 这类实验要报告每次判定的测量时间和样本量，不用另外打点。

**升级：** 旧 Campaign 钉住了框架源码，升级后不能续跑。门槛记录和终验回执多一个 `budget` 字段，比较整条记录的脚本要知道它。改用 `oak_forge.timing` 的测量工具要在 `acceptance.gates` 和对应阶段的 `acceptance.public` 里声明 `timing_integrity_failures`（`{"max": 0}`）。
