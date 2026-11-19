# 领域合同与候选协议

## 冻结与身份

`infra start` 读取四份项目 JSON，验证配置后创建 Campaign。冻结 task、工具输入、资产清单、Skill 正文/元数据/resources 和已安装框架 Python 源码 SHA。四份项目 JSON 的内容复制进 Campaign，原文件的 SHA 只作为来源记录在 `campaign.json.project_files`，之后修改它们不影响已创建的 Campaign。字段总表见 [配置与状态参考](configuration.md)。

冻结输入发生漂移时，`infra run`、`propose`、`retry-stage` 和 `resolve` 拒绝执行；`infra status` 与 `infra context` 照常输出，并在 `integrity.drift` 中列出每个漂移项，旧 Campaign 的历史因此始终可读。工具二进制、SDK、模型资产由项目在 inputs 或资产验证 Worker 中明确绑定。`connection_label` 仅为连接别名；inventory 比较实际 `backend/soc_model/sdk_version/htp_arch/backend_version`。

`task.json.measurement_protocol` 至少包含 `workload_identity`、`latency_scope`、`memory_scope`。项目应增加数据集、shape、误差指标、预热/重复次数、聚合方法、设备电源/温度、并发与放置证据定义。协议整体 SHA 必须出现在测量中。参考资产清单同时约定公开诊断数据与独立验收数据；不得用终验反馈做自动修复。

`task.json.acceptance.gates` 是终验合同。默认包含 `numeric_pass/state_exact/accelerator_coverage` 的严格布尔相等门槛，以及 `latency_ms/memory_bytes` 的数值规则。真实平台 `accelerator_coverage` 要求 true，CPU 样例要求 false。终验要求 gates 里的每一项都被测量并达标。

## 公开门槛

默认的公开门槛是 `numeric_pass/state_exact`（public_quality）和 `latency_ms/memory_bytes`（public_performance）。项目可以用 `acceptance.public` 声明自己的公开门槛，把容差写进冻结合同，由框架比较数值，不再依赖 Worker 自报的布尔值：

```json
"acceptance": {
  "gates": {
    "accuracy_drop": {"max": 0.05}, "kv_mismatch_rate": {"max": 0.0},
    "tokens_per_second": {"min": 5}, "latency_ms": {"max": 12}, "memory_bytes": {"max": 4000000000},
    "accelerator_coverage": {"equals": true}
  },
  "public": {
    "public_quality": {
      "accuracy_drop": {"category": "E_NUMERICAL", "rule": {"max": 0.02}},
      "kv_mismatch_rate": {"category": "E_STATE"}
    },
    "public_performance": {
      "tokens_per_second": {"category": "E_PERFORMANCE"},
      "latency_ms": {"category": "E_PERFORMANCE"}
    }
  }
}
```

- 每个公开门槛必须是 `gates` 里的同名指标，终验也会检查它。`rule` 省略时用终验阈值，给出时是公开数据上的阈值。
- `category` 决定失败类别：public_quality 可用 `E_NUMERICAL/E_STATE`，public_performance 用 `E_PERFORMANCE`。三类各至少一项。多项失败时按声明顺序取第一项的类别，反馈里的 `failed_gates` 列出全部失败项。
- 声明了 `acceptance.public` 后，`numeric_pass/state_exact` 不再是必需项；保留它们时仍必须要求 true。`accelerator_coverage` 只在终验检查。
- 数值指标必须是有限数，`latency_ms/memory_bytes` 不得为负；`equals` 规则要求类型一致，数字 1 不会冒充 true。
- `objective.metric` 可以是任何 public_performance 门槛。

## 平台适配器

内置 `qairt-htp`（限 `htp_arch: V81`）和 `cpu-fixture`。其他后端在 `task.json.adapters` 里声明，随任务一起冻结：

```json
"adapters": {
  "tflite-gpu": {
    "identity": ["backend", "soc_model", "sdk_version", "delegate"],
    "equal": {"runtime_version": "sdk_version"},
    "allowed": {"delegate": ["gpu"]}
  }
}
```

`identity` 是 inventory 必须与冻结 target 逐项一致的字段，至少含 `backend/soc_model/sdk_version`。`equal` 把 inventory 的另一个字段绑定到某个 target 字段。`allowed` 限定 target 字段的取值。`device_resources`（默认 true）要求板端阶段配置资源租约。项目声明的适配器一律按真实硬件处理：scope 为 `target_device`，`accelerator_coverage` 要求 true，内置名称不能重定义。适配器只定义身份门槛，SDK 调用和测量仍由项目工具完成。

## tools.json

每个领域阶段有 `argv: [string,...]`。可选字段：`inputs: [{path,sha256?}]`、`outputs: [{id,path}]`、`resources: [resource_name,...]`、`retries: 0..5`、`timeout_s`、`env_passthrough: [name,...]`、`capture: "stdout"`。工具输入相对项目根目录解析；省略 SHA 时冻结实际字节。`timeout_s` 覆盖 task budget 里的 `stage_timeout_s`。

工具的 `inputs` 只属于声明它的阶段：其他阶段不冻结也不在交接里列出这些文件。评测脚本和终验数据清单因此不会出现在开发阶段的交接里。

`retries` 由工具作者声明“本工具重复执行是安全的”。进程明确结束的失败（非零退出、超时）会用新的 attempt 自动重试，最多该次数。`interrupted`、`orphaned` 等结果不确定的状态从不自动重试。`evaluate` 不允许设置 `retries`。

占位符：`{python}` 当前解释器、`{project}` 项目绝对路径、`{task}` 冻结任务、`{proposal}` 当前假设、`{workspace}` 当前工作区、`{shared}` 共享阶段工作区、`{parent}` 父候选工作区（没有父候选时为空串）。命令在工作区以前台进程运行。不要在 argv 放凭据或使用失管后台进程。

## 共享阶段

`task.json.shared_phases` 列出在 Campaign 级只运行一次的阶段，可选 `inventory`、`reference`、`profile`。`init` 生成的新项目默认三项都共享；省略该字段时每个候选仍跑完整链路。共享阶段在 `CAMPAIGN/shared/` 运行，其回执和输出作为只读输入被每个候选冻结，候选从下一个非共享阶段开始。

共享阶段的工具不能使用 `{proposal}` 或 `{parent}`。候选阶段的工具用 `{shared}/reference.json` 这类路径读取共享输出；未启用共享时 `{shared}` 等于候选工作区，同一条命令在两种布局下都可用。交接里的 `infra.shared` 给出每个共享阶段的回执与输出身份。需要每个候选重新核对平台时，把 `inventory` 留在候选链路里。

实现 Worker 示例配置（脚本由项目提供）：

```json
{
  "implement": {
    "argv": ["{python}", "{project}/workers/implement.py", "--proposal", "{proposal}"],
    "inputs": [{"path": "workers/implement.py"}],
    "outputs": [{"id": "source", "path": "{workspace}/generated/kernel.cpp"}],
    "resources": []
  }
}
```

该脚本可调用真实编程 Agent，必须验证候选 IO/范围，并将生成源码作为上面声明的 output。compile 消费该源码；框架每次 tick 重新核验先前成功阶段的输出 SHA。文件数量可变时声明一个不可变产物清单，并由消费者核验其中每一项。不要只归档编译器的自然语言“完成”。

## 阶段默认输出

| phase | 默认输出 ID / 路径 | 内容 |
|---|---|---|
| inventory | inventory / inventory.json | 实际平台、SDK、后端身份和原始探测证据 |
| reference | reference / reference.json | 参考版本、资产/IO/状态验证结果与证据 |
| profile | profile / profile.json | 原始 profile 路径、瓶颈与测量范围 |
| hypothesis | hypothesis / hypothesis.json | 当前注册假设、预期机制和公开证伪测试 |
| implement | implementation / implementation.json | 源码产物清单、接口与实现范围 |
| compile | build / build.json | 命令回执、产物身份、结构与加载检查 |
| deploy | deployment / deployment.json | 新部署身份、每文件 SHA 和板端确认 |
| public_quality | quality / quality.json | 开发集数值与状态测量 |
| public_performance | performance / performance.json | 开发集延迟与内存测量 |
| evaluate | measurements / measurements.json | 独立终验五项指标及项目额外指标 |

前七个工程阶段的 JSON 结构由项目定义；除 inventory 身份门槛外，框架不自动理解其工程语义。必须由 Worker/后续 verifier 检查实际产物。后续三项测量采用下述协议。

```json
{
  "measurement_source": "target_device",
  "protocol_sha256": "SHA256_OF_CANONICAL_PROTOCOL_JSON",
  "numeric_pass": true,
  "state_exact": true,
  "accelerator_coverage": true,
  "latency_ms": 12.3,
  "memory_bytes": 12345678,
  "evidence": [{"path": "/path/to/candidate/raw-report.json", "sha256": "FULL_SHA256"}]
}
```

用 `oak_forge.runtime.kernel.sha(task['measurement_protocol'])` 计算协议 SHA。quality 和 performance 各自要求其公开门槛声明的指标；evaluate 必须包含 `acceptance.gates` 的全部指标。inventory 也需要 scope、protocol 和 evidence。真实证据必须为当前工作区内的普通文件。`sha256` 可以省略：阶段回执登记的是框架自己计算的字节身份，Worker 报告的 SHA 只用于交叉核对，不一致时拒收。SDK 日志、参考比较输出、profile 等证据内容由独立实现核验，不能用任意空文件证明硬件执行。

## 环境变量与评测隔离

阶段进程只继承白名单内的环境变量：`PATH/HOME/USER/LOGNAME/SHELL/LANG/LANGUAGE/LC_*/TZ/PYTHONPATH/PYTHONHOME/VIRTUAL_ENV/LD_LIBRARY_PATH`，加上 `project.json.env_passthrough`（所有阶段）和 `tools.json.PHASE.env_passthrough`（单个阶段）列出的名称。名称末尾的 `*` 匹配前缀。SDK 路径、设备序列号、代理等变量需要显式列出；宿主环境里的其他凭据不再传给 Worker。Router key 无论如何都不会继承。

把评测放到另一个身份下运行时，在 evaluate 的 argv 里写出切换方式，并让工具只打印结果：

```json
"evaluate": {
  "argv": ["sudo", "-n", "-u", "oak-eval", "/opt/eval/run.sh", "{task}", "{workspace}"],
  "capture": "stdout",
  "resources": ["board-v81"]
}
```

`capture: "stdout"` 表示该阶段的 JSON 输出取自进程输出的最后一行，由 coordinator 写入 `measurements.json`。评测进程不需要工作区的写权限，也不需要访问 runtime 或使用 `WorkerContext`。容器同理，把 `docker run ...` 写进 argv。

框架提供的是这些接入点，不负责创建账户、sudoers、镜像或文件权限，也不核验评测进程实际使用的身份。终验数据应只对评测身份可读。真实设备的 evidence 文件仍须位于候选工作区内，可以给评测身份单独开放一个子目录。

## 迭代与错误分类

hypotheses 每项为 `id/hypothesis/technique/parameters/on_failure`。ID 不可复用；parameters 不可含执行或验收覆盖项。初始候选 `on_failure: []`；后续候选可绑定 `E_NUMERICAL/E_STATE/E_PERFORMANCE`。可选字段：

| 字段 | 含义 |
|---|---|
| `parent` | 已注册的父候选 ID。子候选按父候选的结果触发，冻结父候选的 outcome 和阶段回执，`{parent}` 指向父候选工作区，`development_feedback` 取父候选的公开反馈 |
| `priority` | 整数，默认 0。多个假设同时满足触发条件时先运行优先级高的，相同则按注册顺序 |
| `on_accepted` | 仅在 task 配了 `objective` 时可用。已有候选通过终验后，这类假设继续尝试改进目标值 |

`infra propose` 在 coordinator 运行期间也可以注册新假设，下一次选择候选时生效。

只有框架公开门槛产出的反馈，且 task、候选、measurement SHA 和重新计算的门槛一致，才可选择匹配策略。失败分为四类，状态里的 `failure_class` 标明类别：

| 类别 | 情形 | 结果 |
|---|---|---|
| `candidate` | 公开门槛未过：`E_NUMERICAL/E_STATE/E_PERFORMANCE` | 先用候选内重试额度，用尽后关闭该候选并选择匹配的下一个假设 |
| `infrastructure` | 工具非零退出、超时、失联、输出缺失；平台或测量合同不符：`E_COMPILE/E_DEPLOYMENT/E_TOOL/E_PLATFORM/E_MEASUREMENT` | 停止并等待处理。候选不关闭，不写 outcome，不消耗新的候选预算 |
| `coordinator` | 协调器自身读不到状态或核验报错：`E_COORDINATOR` | 存储类错误先自动重看 3 次。仍失败则停止，候选保持活动，原路径 `infra run` 继续 |
| `final` | 独立 evaluate 给出了不达标结论：`E_FINAL_ACCEPTANCE` | 永久关闭自动调参，不接受新的 proposal，也不能重试 |

evaluate 进程崩溃或超时且没有发布合格格式的测量时，属于 `infrastructure`，没有结论就不关闭 Campaign。evaluate 即使以非零退出，只要已发布格式合格且不达标的测量，仍按 `final` 处理。分类表示失败边界，不替代根因分析。

`task.json.budget.candidate_retries`（默认 0，最多 10）是候选内重试额度。公开门槛失败时，同一候选从 `implement`（编译部署任务从 `compile`）重跑到公开门槛，hypothesis 和共享阶段不重跑，不占用 `max_candidates`。上一轮的回执、输出和门槛反馈移入候选的 `attempts/STAGE/aN/`。Worker 通过交接里的 `attempt` 和 `retries[].evidence.public_feedback` 读到上一轮的公开反馈。

`infrastructure` 停止后的处理方式：

```bash
# 排除故障后，给失败阶段一个新的 attempt；省略 --stage 时取导致停止的阶段
oak-forge infra retry-stage --campaign /path/to/campaign --reason "编译机磁盘已清理"
# 确认该候选无法继续时放弃它，其他起始假设随后可运行
oak-forge infra resolve --campaign /path/to/campaign --action abandon-candidate --reason "板端镜像不支持该布局"
oak-forge infra run --campaign /path/to/campaign
```

重试使用新的 kernel attempt 和新的 job ID，旧 job、旧回执和旧输出保留。阶段进程仍活着（运行中或 `orphaned`）时拒绝重试。`--reason` 和操作者写入 `CAMPAIGN/audit.json` 与候选的 `attempts.json`。先确认外部状态再重试：框架不判断上一次部署在设备上留下了什么。

evaluate 一旦启动过，只能重试 evaluate 本身，不能回头重做开发阶段。共享阶段只能在第一个候选创建之前重试。工具脚本、参考或冻结资产本身需要修改时，仍然创建新 Campaign 并关联旧故障证据。

Campaign 持久化创建时间和已创建候选数；重启不重置预算，离线时间计入 wall budget。预算耗尽不启动新候选，并取消仍在排队、尚未开始执行的 job（状态里的 `cancelled_queued`）；已经在执行的 job 由各自超时/取消机制管理。

`budget.queue_timeout_s` 限定带资源的阶段等待租约的时间。超时的阶段记为 `timed_out`，job 数据里 `error_code` 为 `resource_wait_timeout`，进程从未启动，可以安全重试。

`project.json.resource_policy` 声明资源之间的关系：`requires`（某资源必须与其他资源一起申请）、`implies`（自动追加的资源）、`yields_to`（有其他排队 job 需要某资源时让行）。省略时使用默认策略：`adb_sync` 和 `adb_control` 需要 `board`，自动追加 `adb_transport`，`adb_sync` 让行 `adb_control`。

`infra run --model M` 让模型在同时可运行的多个假设里挑选下一个。发给模型的只有假设 ID、假设文本和已关闭候选的公开门槛摘要，不含终验数值、命令或文件内容；模型不能选择名单之外的项。每次调用记录在 `CAMPAIGN/decisions/`，额度为 `budget.router_calls`。模型出错、返回空或额度用尽时按 `priority` 和注册顺序选择。`--timeout` 限制本次 coordinator 调度时长，不代表取消远端执行。恢复使用原 Campaign 和候选目录。

默认在首个满足约束的候选处完成。`task.json.objective`（例如 `{"metric": "latency_ms", "direction": "min"}`，指标限 `latency_ms/memory_bytes`）开启择优：候选通过终验后 Campaign 继续运行 `on_accepted` 假设，`accepted_candidate` 始终是已通过终验的候选里公开性能测量最优的一个。排序只用框架核验过的公开测量，不使用终验数值。任一候选终验不达标时停止继续调参，保留此前已通过的候选，状态带 `closed` 和 `closed_by`。预算用尽时同样保留已通过的候选。

每个候选的 outcome 记录 `sequence`、`rounds`、`parent` 和公开门槛摘要 `public`。状态里的 `best_candidate` 是迄今最接近目标的候选，未通过终验的也参与比较。公开失败和最终回执保留；归档 outcome 的内容哈希与 lineage，完整资产仍需保存工作区。自动执行跨用户/跨主机的持久服务、持续模型决策或 Skill 自动升级不在当前实现范围。
