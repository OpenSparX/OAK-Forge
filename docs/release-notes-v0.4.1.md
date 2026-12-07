# OAK-Forge v0.4.1 版本说明

v0.4.1 修复 V0.4 实验（技术报告 Q10）用脚本逐项测出的 v0.4.0 四处缺陷，不增加新的治理环节。复测在报告仓库的 `experiments/v041_mechanisms`。

1. **框架没写过的记录不再算数（排行榜、晋级、早停、`infra status` 共用）**
   - 新模块 `records.py` 在读取任何候选的公开门结果之前核对：测量文件与该阶段的回执、候选运行时账本一致；门结果写明的任务、候选和测量哈希都对得上；门结果本身在门阶段回执与账本里（门通过时），或在已归档的候选结案记录里（门失败时）；门结果里的数值由框架从原始测量重新算一遍（含成对统计量）。
   - 对不上的记录：排行榜不排名、不进帕累托前沿；晋级不拿它当基准或擂主；早停不计它；`infra status` / `infra resume` 在 `integrity.records` 里列出。
   - 边界：同一账户下把记录、回执、运行时账本和归档结案记录一起改写，仍然发现不了；真正的边界是让门服务以另一个用户运行。

2. **排行榜标明每行是在什么输入上测的，并能自动重建**
   - 项目在 `.oak-forge/campaigns.json` 登记每个 Campaign；每次 `infra query` 先重新索引登记过的 Campaign（输出里的 `refreshed`）。删掉索引、或索引由 v0.4.0 写成，都会自动重建。
   - 每行带 `integrity` 和 `inputs`（`current`、变化的冻结输入、`successor`）。冻结输入已变化的 Campaign 的行排在所有当前行之后，不进帕累托前沿；`--include-stale` 才与当前行同场排名。

3. **晋级比较原始测量，而不是两个上界**
   - 晋级指标是成对 `ratio` / `ratio_bound` 门时，直接用挑战者与擂主各自的原始成对比值：估计的增益达到 `min_relative_gain`，且单侧 Welch 置信界（`promote.<阶段>.confidence`，默认取该成对门的置信度）表明确实更快，才晋级。
   - 没有原始成对数据时仍按旧规则比较数值，晋级记录写明 `comparison: values`、“裕度是唯一的抗噪手段”。

4. **早停覆盖 `submit --run` / `run --only`，且不再关闭 Campaign**
   - 耐心耗尽后，点名判某个候选会被拒绝，错误码 `E_EARLY_STOPPED`（提交仍已存好、登记）。要继续判，用 `--past-patience "理由"`，理由写进审计日志。
   - 早停只结束自动调参：仍可登记新工作，`next` 给出 `deliver` 与 `--past-patience` 两条路。

5. **源码审查：少误拒、少漏检**
   - 宽泛的 `except`（裸 except / `Exception` / `BaseException`）必须在每条路径上都抛出或退出；v0.4.0 只要看到任何 `raise` 就放行，`if os.environ.get(...): raise` 之后回退到参考实现能通过。
   - 窄异常（点名的异常类）只在审查结果的 `notes` 里报告，不再拒绝：V0.4 实验 60 个合法交付 kernel 中有 8 个在零拷贝 `t.view()` 外包 `except RuntimeError` 再换布局路径，进的仍是同一个 Triton kernel，任何关于异常处理的语法规则都分不清它与回退。标了 `oak-fallback` 的窄异常仍列入已声明兜底。
   - 新增 `discipline.reference_symbols`：声明任务的参考实现（`模块.函数` 或 `模块.*`）。候选代码里对它的任何使用（直接调用、别名、`getattr`、`importlib.import_module`、分派表、`import *`）都判为 `reference_use`，与控制流无关；项目自己的测量工具不受这条约束。
   - 提交审查和 implement 门会跟随被审文件的本地 import 一起审（结果里的 `followed`），但不进入 Campaign 的冻结输入。

6. **运行期探针 `oak_forge.probes`**
   - 项目自己的公开门工具可以逐个输入统计参考实现调用次数和 Triton kernel 启动次数，作为门值上报（`reference_calls` 最大 0，`kernel_launches_min` 最小 1）。数不了时直接报错，不报 0。
   - 纯计算形式的回退（`if` 分支切到手写 PyTorch 数学）任何语法审查都看不见，只有探针能看见；但探针只看得见它跑过的输入，所以公开输入必须覆盖合同里的每类输入。
