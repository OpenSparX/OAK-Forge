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
- 容差也可以不靠人定，而是从参考实现自身的误差校准出来：把 `rule` 换成 `"calibrate": {"factor": 2.0, "floor": 0.001}`。reference 阶段的输出需包含 `"self_error": {"指标名": [e1, e2, e3]}`，即参考实现换种子或换求和顺序后与自己比较得到的误差，至少 `min_samples` 个（默认 3）。公开阈值取 `max(factor × 最大自身误差, floor)`，并记录在门槛反馈的 `calibrated` 里。校准出的阈值超过终验阈值时按 `E_MEASUREMENT` 停下：这说明参考实现自己都不稳定，不能让它的不稳定被容差吸收。`calibrate` 只用于终验规则为单个 `max` 的指标，不能与 `rule` 或成对门槛同用。
- `category` 决定失败类别：public_quality 可用 `E_NUMERICAL/E_STATE`，public_performance 用 `E_PERFORMANCE`。三类各至少一项。多项失败时按声明顺序取第一项的类别，反馈里的 `failed_gates` 列出全部失败项。
- 声明了 `acceptance.public` 后，`numeric_pass/state_exact` 不再是必需项；保留它们时仍必须要求 true。`accelerator_coverage` 只在终验检查。
- 数值指标必须是有限数，`latency_ms/memory_bytes` 不得为负；`equals` 规则要求类型一致，数字 1 不会冒充 true。
- `objective.metric` 可以是任何 public_performance 门槛。

## 成对测量

单次测量的绝对值会随设备温度、频率和负载漂移。把一个门槛声明为成对门槛后，Worker 不报这个指标的数值，只报基线与候选在同一个作业里测到的原始样本对，由框架计算判定用的量。

**统计量必须显式声明，没有默认值。** `statistic` 决定框架怎么把样本对变成一个数。门槛名字和样本形状都说明不了该用哪个统计量，所以框架不猜：没写 `statistic` 的声明在 `infra plan` 就是配置问题，到了运行期按 `E_MEASUREMENT` 拒绝。把一个 p 值当比值来算，或者把比值当 p 值来算，两个方向都不会抛异常、只会静默给出一个错的结论，这是必须在声明层面挡住的原因。

| `statistic` | 适用于 | 额外字段 |
|---|---|---|
| `ratio` | 延迟、吞吐、内存这类正数量 | `min_pairs`（默认 3）、`noise_floor`（默认 0.015） |
| `discordant_sign` | 逐项的 0/1 结果，例如每道题答对与否 | `min_pairs`（默认 3） |

### `ratio`：比值与噪声下限

```json
"acceptance": {
  "gates": {"latency_ratio": {"max": 0.9}},
  "paired": {"latency_ratio": {"statistic": "ratio", "min_pairs": 3, "noise_floor": 0.015}}
}
```

```json
"pairs": {"latency_ratio": [
  {"baseline": 12.31, "candidate": 9.84},
  {"baseline": 12.40, "candidate": 9.97},
  {"baseline": 12.28, "candidate": 9.80}
]}
```

框架计算三个量，写进门槛反馈的 `paired`：

- `value`：各对比值 `candidate / baseline` 的几何平均。
- `noise`：比值的相对波动 `(最大 − 最小) / 最小`，不低于声明的 `noise_floor`。
- `bound`：悲观端的比值。`max` 门槛取 `value × (1 + noise)`，`min` 门槛取 `value × (1 − noise)`。

门槛按 `bound` 判定，所以余量小于测量噪声的结果不算通过。基线或候选不是正数按 `E_MEASUREMENT` 处理——这正是逐项 0/1 结果不能用 `ratio` 的地方。

### `discordant_sign`：配对二元结果的精确检验

逐项的对错不是比值量。候选和基线都答对或都答错的题不携带信息，只有结论不一致的题（b、c）携带信息。框架对不一致对做**精确的双边符号检验**，即不走卡方近似的 McNemar 检验，用整数算术，`value` 就是精确的 p 值：

```json
"acceptance": {
  "gates": {"mcnemar_p_value": {"max": 0.05}},
  "paired": {"mcnemar_p_value": {"statistic": "discordant_sign", "min_pairs": 30}}
}
```

```json
"pairs": {"mcnemar_p_value": [
  {"baseline": 1, "candidate": 1},
  {"baseline": 1, "candidate": 0},
  {"baseline": 0, "candidate": 1}
]}
```

反馈的 `paired` 记录 `value`（p 值）、`candidate_wins`、`candidate_losses`、`discordant`（b + c）和 `pairs`（总对数）。基线和候选必须是 0 或 1（JSON 的 `true`/`false` 也接受），其他值按 `E_MEASUREMENT` 处理。没有不一致对时 p 值是 1.0 —— 平局就是平局，不会变成一个刚好接近 1 的比值。

### 两种统计量共同的规则

成对门槛的终验规则必须只有一个 `min` 或一个 `max`。样本不足 `min_pairs`，或者测量里直接报了该指标的数值，都按 `E_MEASUREMENT` 处理。公开阶段和 evaluate 用同一套算法。

`objective.metric` 是 `ratio` 成对门槛时，outcome 记录 `value` 和 `noise`。交付候选只在新候选的增益超过双方噪声的较大者时才更换，噪声范围内的“更快”不算改进。

## 平台适配器

内置三个：

| 后端 | scope | 加速器 | 证据校验 | 用途 |
|---|---|---|---|---|
| `qairt-htp` | `target_device` | 要求 | 是 | 真实板卡，限 `htp_arch: V81` |
| `cpu-measured` | `cpu_measured` | 不要求 | **是** | 真数据、真测量，但跑在 CPU 主机上 |
| `cpu-fixture` | `cpu_protocol_fixture` | 不要求 | 否 | 合成数值，只验证流程 |

`cpu-measured` 存在的原因是：“没有加速器”和“证据不用校验”是两件不同的事。只有合成的协议样例跳过证据校验；`cpu_measured` 和真实设备一样要求 `workload/reference/io_contract` 三类清单，证据文件也一样逐个核哈希。

其他后端在 `task.json.adapters` 里声明，随任务一起冻结：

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

每个领域阶段有 `argv: [string,...]`。可选字段：`inputs: [{path,sha256?}]`、`outputs: [{id,path}]`、`resources: [resource_name,...]`、`retries: 0..5`、`timeout_s`、`env_passthrough: [name,...]`、`capture: "stdout"`、`canary: {argv, expect?}`（反向测试，见“编码纪律”）。工具输入相对项目根目录解析；省略 SHA 时冻结实际字节。`timeout_s` 覆盖 task budget 里的 `stage_timeout_s`。

工具的 `inputs` 只属于声明它的阶段：其他阶段不冻结也不在交接里列出这些文件。评测脚本和终验数据清单因此不会出现在开发阶段的交接里。

`retries` 由工具作者声明“本工具重复执行是安全的”。进程明确结束的失败（非零退出、超时）会用新的 attempt 自动重试，最多该次数。`interrupted`、`orphaned` 等结果不确定的状态从不自动重试。`evaluate` 不允许设置 `retries`。

占位符：`{python}` 当前解释器、`{project}` 项目绝对路径、`{task}` 冻结任务、`{proposal}` 当前假设、`{workspace}` 当前工作区、`{shared}` 共享阶段工作区、`{parent}` 父候选工作区（没有父候选时为空串）、`{upstream:名字}` 上游交付候选的工作区。命令在工作区以前台进程运行。不要在 argv 放凭据或使用失管后台进程。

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

## 编码纪律

编程 Agent 有三个习惯会损害 infra 任务的结论：吞掉异常继续跑、加没人要求的兜底分支、用自己造的缩写写报告。前两个把失败变成一个看起来正常的数字，第三个让别人无法复核。`task.json.discipline` 打开三类机械检查：

```json
"discipline": {
  "fallbacks": {"cache-miss": "缓存未命中时重新计算，结果相同"},
  "glossary": {"KV": "注意力的键值缓存"},
  "report": true
}
```

三个键都可省略。`fallbacks` 是允许存在的兜底路径，键是标识，值是允许它的理由。`glossary` 是术语表；不写这个键就不检查术语，写成 `{}` 表示所有自造术语都要就地解释。`report` 默认为 true。新建的真实项目默认带一个空的 `discipline`；`--fixture` 样例不带。没有 `discipline` 的项目行为不变。

### 检查什么

| 语言 | 规则 | 被标出的写法 |
|---|---|---|
| Python | `swallowed_exception` | `except:`、`except Exception`、`except BaseException`，且处理块里没有 `raise` 也没有退出进程；`contextlib.suppress(Exception)` |
| Python | `discarded_exception` | 任何类型的 `except`，处理块只有 `pass`、`continue` 或 `...`；`contextlib.suppress(具体类型)` |
| Python | `ignored_exit_status` | 作为独立语句的 `os.system(...)`、`subprocess.call(...)`，以及没有 `check=True` 的 `subprocess.run(...)` |
| Python | `constant_gate_value` | 门槛名直接对应一个字面常量：`{"numeric_pass": True}` 或 `value["numeric_pass"] = True`。这道门槛永远不会不通过 |
| Python | `unparseable` | 当前解释器解析不了的文件。查不了就不算干净 |
| Shell | `ignored_exit_status` | `命令 \|\| true`、`命令 \|\| :` |
| Shell | `errors_disabled` | `set +e`、`set +o errexit` |
| C/C++ | `swallowed_exception` | `catch (...)` 的处理块里没有 `throw`、`abort`、`exit`、`terminate` |

不标出的写法：捕获后重新抛出；捕获后退出进程；捕获具体类型并做了实际处理（例如 `except KeyError: value = compute(key)`）；把 `subprocess.run` 的结果赋给变量。

**兜底必须声明。** 确实需要的兜底，在被标出的那一行或它的上一行写注释 `oak-fallback: 标识`，标识必须在 `discipline.fallbacks` 里：

```python
try:
    return CACHE[key]
except KeyError:  # oak-fallback: cache-miss
    pass
```

没有标记是违规；标记了但标识没有声明，是 `undeclared_fallback`，同样违规。声明过的兜底不算违规，但会连同文件和行号列在 `infra plan` 和 `infra digest` 里，复核的人能看到每一条兜底路径在哪。

### 在哪里检查

| 时机 | 检查对象 | 不通过的后果 |
|---|---|---|
| `infra plan`、`infra start` | 项目自己的工具：`tools.json` 里声明的 `inputs`，以及命令里以绝对路径（含 `{project}`）写出的脚本 | 配置问题，Campaign 不能创建 |
| `implement` 之后的 `implement_gate` | 候选这一轮的改动：`implement` 阶段声明的 `outputs`，加上 `implementation.json` 的 `sources` 列出的文件和目录；以及变更报告 | `E_DISCIPLINE`，见下 |
| 注册假设（`hypotheses.json`、`infra propose`） | 假设文本里的术语 | 拒绝注册 |
| 带 `canary` 的阶段之前 | 工具对坏输入的反应 | `E_CANARY`，见下 |

工具脚本是做测量的那一方。测量脚本里一处 `except Exception: return 默认值`，之后的任何门槛都分辨不出这个数是测出来的还是默认的，所以它在创建 Campaign 之前就要过关。

### implement 的输出

打开 `discipline` 后，`implementation.json` 需要多两个字段：

```json
{
  "sources": ["kernel", "scripts/pack.sh"],
  "report": {
    "changed": "把求和改成带缓存的精确整数累加",
    "expected": "结果不变，重复输入更快",
    "unverified": ["没有在真实加速器上测过"]
  }
}
```

- `sources`：这一轮改动的源文件或目录，相对工作区。必须写出来，没有源码改动就写 `[]`。缺这个字段是违规，因为“没列”和“没有”是两回事。
- `report`：三个固定字段。`changed` 和 `expected` 各一句话，`unverified` 是没有验证过的事项列表，可以为空。每条不超过 400 字符，列表不超过 10 条。`discipline.report: false` 时不要求。

`implement_gate` 是框架执行的阶段，结果写在 `implement_gate.json`：`passed`、`violations`（每条有 `rule`，源码类的还有 `file`、`line`、`code`）、`fallbacks`（用到的已声明兜底）、`files` 和 `reviewed_sha256`（检查了哪些文件的哪些字节）、`report`。

`E_DISCIPLINE` 说的是“写法或报告不合格”，不是“这个假设不行”，所以处理方式与公开门槛失败不同：

- 有候选内重试额度（`budget.candidate_retries`）时，从 `implement` 重做，Worker 在交接的 `retries[].evidence.public_feedback` 里读到违规清单。它与公开门槛失败共用同一份额度。
- 额度用完时停下，候选保持打开，不写 outcome，不触发其他假设。修好后 `infra retry-stage`（省略 `--stage` 时重做 `implement`），或 `infra resolve` 放弃。
- 它不进 `dead_ends`，也不能写进假设的 `on_failure`。

### 术语

术语检查针对两处给人读的文字：假设的 `hypothesis`，变更报告的三个字段。

被当作自造术语的拉丁字母词：带数字的（`W4PC`、`u8`）、有两个以上大写字母的（`KV`、`RoPE`）、驼峰写法的（`maxTokens`）、带下划线的（`top_k`）、不含元音字母因而读不出来的（`Swf`、`ctx`）。这样的词必须满足下面之一：

- 在 `discipline.glossary` 里；
- 就地解释，写成 `术语（解释）` 或 `TERM (meaning)`。半角括号前要有空格：`Half_up(x)` 是一次调用，不算解释；
- 是任务自己声明的标识：门槛名、阶段名、失败类别、`target` 里的值、这条假设自己的 ID、技术名和参数名。`workload` 的描述是自由文本，在那里出现过不算有定义；
- 是通用单位和缩写：`ms`、`MB`、`Hz`、`CPU`、`GPU`、`NPU`、`SDK`、`API`、`JSON` 等。

术语表冻结在 Campaign 里。运行期间提出的新假设用到新术语时，就地解释即可，不需要新建 Campaign。`infra digest` 的 `target.discipline.glossary` 带着整张术语表，读摘要的人不用另找。

### 反向测试

`tools.json` 的任何阶段都可以声明一个反向测试：同一个工具，喂一份项目故意弄坏的输入，它必须拒绝。

```json
"public_quality": {
  "argv": ["{python}", "{project}/tools/quality.py", "--reference", "{shared}/reference.json", "--out", "{workspace}"],
  "canary": {
    "argv": ["{python}", "{project}/tools/quality.py", "--reference", "{canary}/missing.json", "--out", "{canary}"],
    "expect": "reference missing"
  }
}
```

框架在该阶段之前插入阶段 `public_quality_canary`，用同样的输入、资源租约、超时和环境变量运行 `canary.argv`。判定规则：

- 工具以非零退出码结束，算拒绝。写了 `expect` 时，stderr 里还必须出现这段文字，避免把无关的崩溃（缺依赖、路径写错）当成正确的拒绝。
- 工具以 0 退出，说明它把失败变成了结果。阶段失败，类别 `E_CANARY`，归为 `infrastructure`：停下等处理，真正的测量阶段不会运行。工具脚本通常是冻结输入，改它需要新建 Campaign；原因在冻结输入之外（环境、未冻结的依赖）时，排除后 `infra retry-stage`。
- 超时不算拒绝，按普通的阶段超时处理。

`{canary}` 是 `工作区/canary/阶段名`，运行前已创建。反向测试的命令应该把输出写到这里，不要写到真实输出的位置。结果记录在 `阶段名_canary.json`：`exit_code`、`refused`、`stderr_tail`。

候选阶段的反向测试每个候选都会跑一次，候选内重试也会连同下游的反向测试一起重跑，所以反向测试应该便宜。共享阶段的反向测试整个 Campaign 只跑一次。`canary.argv` 不能与 `argv` 相同；共享阶段的反向测试不能使用 `{proposal}` 和 `{parent}`。

### 这些检查看不到什么

- **只看列出来的文件。** 不跟随 `import`，不看没有列进 `inputs`、命令或 `sources` 的文件。Worker 不列出自己改过的文件，框架不会知道。
- **只认固定的几种写法。** `if result is None: return 0`、`dict.get(key, 默认值)`、捕获具体异常后返回默认值，都不会被标出。它们同样可能掩盖失败，需要人看。
- **`sources` 列出的文件没有回执保护。** 声明为阶段 `outputs` 的文件有 SHA 回执；只在 `sources` 里列出的文件，检查之后被后续阶段改动，框架不会发现。`reviewed_sha256` 记录了检查时的字节，可用于事后比对。
- **术语检查是拼写规则，不是词典。** 拼得像普通单词的自造词（例如 `Swi`、`absmax`）不会被标出；反过来 `float32` 这类常见词会被要求解释一次。
- **反向测试只证明工具拒绝了那一种坏输入。** 其他坏法需要各自的反向测试，一个阶段目前只能声明一个。
- **绑定目标合同的任务**，合同的 `stages` 需要列出新增的阶段名（`implement_gate`、`阶段名_canary`）。

Worker 提交前可以自查：`python -m oak_forge.discipline scan --task task.json 路径...`，输出与框架检查相同，有违规时退出码为 1。

## 相互依赖的任务

有些任务不是孤立的：量化要落在算子接受的范围内，算子开发要对得上量化计算图的数据格式。框架支持两种依赖，都写在 `task.json` 里。

| 情况 | 用什么 | 效果 |
|---|---|---|
| 对方的边界已定，本任务必须遵守 | `interfaces` | 边界的每一条都对应一道由框架判定的门槛，缺一条就不能创建 Campaign |
| 本任务建立在另一个任务的交付物上，而它可能更新 | `upstream`、`predecessor` | 钉住用到的那一版；对方有了新版本时在状态里指出；重做时带上之前学到的东西 |

两边要一起改、候选要交叉组合的联合设计不在支持范围内，见本节末尾。

### 接口合同

接口合同是一份带版本的 JSON 文件，由定边界的一方维护，依赖它的各方各自冻结一份：

```json
{
  "interface": "w4pc-weights",
  "version": 3,
  "conditions": {
    "swi_within_int8": {"description": "每通道缩放整数在 1..127", "rule": {"equals": true}},
    "code_domain_within_7": {"description": "码值在 -7..7", "rule": {"equals": true}}
  }
}
```

任务里声明：

```json
"interfaces": [{"name": "w4pc-weights", "path": "contracts/w4pc.json", "role": "requires", "version": 3}]
```

`role` 是 `provides`（本任务的交付物要满足它）或 `requires`（本任务依赖它），两种角色的检查相同。`version` 可省略；写了就必须与文件里的一致。

`infra plan` 对合同里的每一条 `conditions` 检查两件事，任一不满足都是配置问题：

- 任务的终验合同里有同名的门槛，而且规则与合同里的完全相同。
- 这道门槛也在公开门槛里，也就是每个候选在开发阶段都会被框架测到。

这样一条边界就不会只是“写在文档里”。合同文件本身进入冻结清单，Campaign 运行期间对方改了合同，本 Campaign 会因输入漂移停下。

**门槛必须真的测。** 声明了 `discipline` 时，源码检查多一条规则 `constant_gate_value`：工具脚本里把门槛名直接对应到一个字面常量（`{"code_domain_within_7": True}`，或 `value["code_domain_within_7"] = True`）会被标出。这样的门槛永远不会不通过，等于没有。确实由构造保证的值，改成算出来再报，或标成已声明的兜底。

### 上游交付物

```json
"upstream": [{"name": "kernel", "campaign": "../kernel-campaign"}]
```

`campaign` 是另一个 Campaign 的目录，它必须已经有通过终验的候选。创建本 Campaign 时：

- 记下上游当时交付的候选，把它的 outcome 和阶段回执放进冻结清单。之后这些字节变了算输入漂移。
- 工具命令里可以用 `{upstream:kernel}`，它替换为上游那个候选的工作区。
- 两边声明了同名接口时（上游 `provides`，本任务 `requires`），两份合同文件必须逐字节相同，否则不能创建。
- 在上游目录里登记一条“谁建立在我的哪个候选上”（`dependents.json`）。上游目录不可写时不登记，本 Campaign 的冻结记录里 `registered` 为 false。

**上游更新了怎么办。** 上游交付了更新的候选时，本 Campaign 钉住的字节并没有变，所以这不算漂移，也不阻止运行。变的是结论的适用范围：

- 本 Campaign 的 `infra status` 里 `upstream[].stale` 变为 true，`infra resume` 的 `attention` 写明“结果只对钉住的那一版成立”。
- 上游的 `infra status` 里 `dependents[].stale` 变为 true，`infra resume` 的 `attention` 列出哪些 Campaign 还建立在旧的交付物上。

框架不会自动重跑下游。要跟上新的上游，新建一个 Campaign，并在任务里写 `"predecessor": "../旧的-campaign"`。

### 带上之前学到的

`predecessor` 指向同一任务此前的一个 Campaign。创建时框架把它的候选清单、死路清单、未关闭的记录和它当时所用的上游版本复制进新 Campaign，出现在 `infra digest` 的 `predecessor` 里，`infra resume` 给出条数。

这些内容是背景，不是证据：它们是在另一组输入下测出来的，新 Campaign 的任何判定都不使用它们。它的用处是让提假设的一方知道哪些路上次没走通。

### 做不到的

- **不支持联合设计。** 一个 Campaign 仍然只有一种任务类型、一份验收合同；没有“这个量化候选配那个算子候选”的组合，也没有两边交付物合在一起跑的联合验收阶段。
- **上游更新不会主动通知。** `stale` 是读状态时算出来的，不是事件；`status --since` 不会因此唤醒调用方。
- **登记是尽力而为。** 上游目录不可写，或下游被移动、删除，上游的名单就不完整。
- **接口合同只管能写成门槛的条件。** 数据布局、调用顺序这类写不成一个数值规则的约定，仍然要靠 Worker 自己核对。
- **`predecessor` 只带一层。** 更早的 Campaign 要靠它自己的 `predecessor` 记录往回找。

## 接手简报与记录

长任务会比发起它的对话活得久。对话被压缩或换了一个会话之后，Agent 只留在上下文里的东西就没了：为什么提这个假设、排除过什么、还有什么没弄清。让它自己写总结也不可靠，总结的盲区和它当时的盲区一样。框架为此提供三样东西，原则是同一条：**状态由框架从自己的文件里拼出来，Agent 的推理写成记录由框架原样送回，凡是会随时间变长的内容都有上限并说明省略了多少。**

### 接手简报

```bash
oak-forge infra resume --campaign /path/to/campaign [--max-chars 6000]
```

给一个什么都不记得的 Agent：只读这一份，就知道现在在哪、下一步做什么。结构固定：

| 字段 | 内容 |
|---|---|
| `goal`、`target`、`acceptance` | 任务目标、平台、终验门槛和择优目标 |
| `rules` | 每次都重新给出的约束。第一条是“以这份简报和它指向的文件为准，不以对早先对话的记忆为准”；声明了 `discipline` 时附带四条写法要求 |
| `state` | 状态、失败类别、失败阶段、活动候选、已用候选数和剩余时间 |
| `next` | 现在该做什么：`do` 一句话，`commands` 可以直接执行的命令，`read_first` 先读哪些文件（工具失败时是该阶段当前这次尝试的输出日志）。完全由状态推出，每一种停止状态都有对应的一条 |
| `focus` | 活动候选（没有时取最接近目标的候选）被框架的门槛判为不合格的地方 |
| `tried` | 试过的候选，新的在前：状态、技术、假设、理由、轮数、最后一次不合格在哪 |
| `dead_ends` | 公开失败的轮次，新的在前 |
| `untried` | 尚未运行的假设，已满足触发条件的在前 |
| `notes` | 未关闭的记录，新的在前，原文 |
| `pointers` | 完整材料在哪：Campaign 目录下的文件，和能给出更多细节的命令 |
| `omitted` | 每个列表省略了几条，多少段文字被截短 |
| `size` | 实际字符数、上限、是否在上限内 |

**体积上限。** `--max-chars` 是整份简报按 `infra resume` 实际输出计的字符数，默认 6000，最小 2000。规则：

- `tried`、`dead_ends`、`untried`、`notes` 四个列表各有条数上限（8、5、8、12）。超过上限或超出总字符数时，从当前最长的列表里一条一条去掉最旧的，直到放得下。
- 假设和理由超过 240 字符的截短，目标超过 400 字符的截短。
- 去掉和截短的数量都写在 `omitted` 里。简报不会不声不响地少东西。
- `goal`、`rules`、`state`、`next`、`acceptance`、`pointers` 不参与裁剪。只有它们就超过上限时，照常输出，`size.within` 为 false。

所以 Campaign 跑得再久、候选和记录再多，这份简报的大小不变，变的只是 `omitted` 里的数字。要看被省略的内容，用 `infra digest` 和 `infra context --full`。

`infra status --since CURSOR` 在需要处理时（`wake: true`）会附带 `resume` 字段，给出这条命令：被唤醒的一方可能已经不记得之前的事了。

### 记录

```bash
oak-forge infra note --campaign /path/to/campaign --kind decision \
  --text "先修数值再调性能：基线每个和都多一" [--candidate ID] [--resolves 3 5] [--actor NAME]
```

| 字段 | 含义 |
|---|---|
| `--kind` | `decision` 决定、`assumption` 假定、`finding` 发现、`question` 没弄清的问题 |
| `--text` | 一条记录，最多 400 字符。更长的内容写进文件，记录里写文件名 |
| `--candidate` | 这条记录针对哪个已注册的假设。省略表示针对整个 Campaign |
| `--resolves` | 这条记录回答或取代了哪几条未关闭的记录。被关闭的记录保留在文件里，不再出现在简报和交接里 |

记录写在 `CAMPAIGN/notes.json`，只追加，每条有编号、时间和写的人。它有自己的锁，协调器运行期间也可以写。它不是冻结输入，写记录不会造成漂移。任务声明了 `discipline.glossary` 时，记录里的自造术语同样要有定义。

框架对记录只做两件事：存下来，原样送回。它不改写、不合并、不总结，也不判断记录对不对。

**什么该写成记录。** 只存在于 Agent 上下文里、下一个会话需要的东西：为什么选这条路、排除了什么及原因、依赖的假定、还没弄清的问题。框架已经记下的事实（门槛结果、数值、重试原因）不用再写一遍。终验的数据不能写进记录，记录会出现在开发阶段的交接里。

假设的 `rationale` 字段是同一类信息里与某个假设绑定的那部分：为什么是它、为什么是现在。它随假设一起注册，出现在 `infra digest` 和简报里。

### 阶段交接

Worker 的交接（`oak-forge context --stage S`，或 SDK 的 `ctx.handoff()`）现在带 `notes`：与本候选有关的未关闭记录，即针对本候选的和针对整个 Campaign 的，新的在前，最多 12 条，超出的数量在 `notes_omitted` 里。

精简交接（`--brief`，或 `ctx.handoff(brief=True)`）是给编程 Agent 的那一份，它的大小不随 Campaign 运行时间增长：

- 上游回执只给路径，不给内容。
- `infra` 只有 `kind`、`target`、`scope`、当前假设、公开反馈的路径、写法要求，以及 `task_file` 和 `notes_file` 两个指针。完整的冻结任务不在里面，按 `task_file` 去读。共享阶段和父候选只给工作区路径。
- `retries` 只保留最近 3 次，更早的数量在 `retries_omitted` 里。
- `notes` 同上，最多 12 条。

Worker 也可以写记录：`ctx.note("finding", "...")`，自动带上候选和阶段名；`ctx.notes()` 读回与本候选有关的未关闭记录。

### 这些做不到什么

- **框架不知道 Agent 有没有把该写的写下来。** 没写成记录的推理，换了会话就没了。框架能保证的只是写下来的会原样送回。
- **记录的内容没有人核对。** 一条错误的假定会被原样送给下一个会话。发现错了，用 `--resolves` 关掉它并写一条新的。
- **外层 Agent 自己的上下文不归框架管。** 框架不知道它什么时候被压缩，也不会主动提醒；能做的是让它任何时候用一条命令拿回全部状态。
- **上限按字符数计，不是按 token 计。** 中文内容的 token 数与字符数的比例和英文不同，6000 字符大约对应两三千 token，只是一个量级。
- **完整交接没有上限。** 默认的完整交接仍然带整个冻结任务和上游回执的内容，供脚本类 Worker 使用。交给编程 Agent 时应当用精简交接。

## 迭代与错误分类

hypotheses 每项为 `id/hypothesis/technique/parameters/on_failure`。ID 不可复用；parameters 不可含执行或验收覆盖项。初始候选 `on_failure: []`；后续候选可绑定 `E_NUMERICAL/E_STATE/E_PERFORMANCE`。可选字段：

| 字段 | 含义 |
|---|---|
| `parent` | 已注册的父候选 ID。子候选按父候选的结果触发，冻结父候选的 outcome 和阶段回执，`{parent}` 指向父候选工作区，`development_feedback` 取父候选的公开反馈 |
| `priority` | 整数，默认 0。多个假设同时满足触发条件时先运行优先级高的，相同则按注册顺序 |
| `on_accepted` | 仅在 task 配了 `objective` 时可用。已有候选通过终验后，这类假设继续尝试改进目标值 |
| `rationale` | 为什么提这个假设、为什么是现在，最多 400 字符。出现在轨迹摘要和接手简报里，见“接手简报与记录” |

`infra propose` 在 coordinator 运行期间也可以注册新假设，下一次选择候选时生效。

只有框架公开门槛产出的反馈，且 task、候选、measurement SHA 和重新计算的门槛一致，才可选择匹配策略。失败分为四类，状态里的 `failure_class` 标明类别：

| 类别 | 情形 | 结果 |
|---|---|---|
| `candidate` | 公开门槛未过：`E_NUMERICAL/E_STATE/E_PERFORMANCE` | 先用候选内重试额度，用尽后关闭该候选并选择匹配的下一个假设 |
| `candidate` | 实现的写法或报告不合格：`E_DISCIPLINE` | 先用候选内重试额度重做 `implement`；用尽后停止并等待处理，候选不关闭，不触发其他假设 |
| `infrastructure` | 工具非零退出、超时、失联、输出缺失；平台或测量合同不符；工具接受了反向测试的坏输入：`E_COMPILE/E_DEPLOYMENT/E_TOOL/E_PLATFORM/E_MEASUREMENT/E_CANARY` | 停止并等待处理。候选不关闭，不写 outcome，不消耗新的候选预算 |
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

### 轨迹摘要

`oak-forge infra digest --campaign C` 输出一份固定结构的摘要，`infra context --full` 里的 `digest` 字段是同一份内容。它由框架从自己写的门槛反馈文件机械拼出，不经过任何模型总结，也不包含终验测量。提出下一个假设之前先读它，不必翻原始文件。

| 字段 | 内容 |
|---|---|
| `target` | 终验门槛、公开门槛声明、成对门槛和择优目标。声明了 `discipline` 时还有术语表、允许的兜底，以及项目工具里实际用到的兜底及其位置 |
| `candidates` | 每个已创建的候选：假设、技术、参数、状态（`active` 正在跑、`open` 已创建未关闭、`accepted`、`closed`、`abandoned`），以及每一轮两道公开门槛的结论、失败项、测得的数值、`paired` 和 `calibrated`。声明了 `discipline` 时，每一轮还有 `discipline`：实现门槛的结论、违规清单、用到的兜底和这一轮的变更报告 |
| `curve` | 按候选和轮次排列的进展：通过了几道公开门槛、目标指标的值 |
| `dead_ends` | 所有公开失败的轮次：用了什么技术和参数，败在哪些门槛，数值是多少 |
| `not_run` | 尚未运行的假设，以及它现在是否满足触发条件 |
| `interventions` | 操作者和 Campaign 做过的重试与放弃 |

每个门槛结论带 `verified`，表示反馈文件的 task SHA 和候选 ID 与当前 Campaign 一致。候选内每次重试结束一轮，轮次记录里的 `ended_by` 写明是谁、因为什么结束了这一轮。

evaluate 一旦启动过，只能重试 evaluate 本身，不能回头重做开发阶段。共享阶段只能在第一个候选创建之前重试。工具脚本、参考或冻结资产本身需要修改时，仍然创建新 Campaign 并关联旧故障证据。

Campaign 持久化创建时间和已创建候选数；重启不重置预算，离线时间计入 wall budget。预算耗尽不启动新候选，并取消仍在排队、尚未开始执行的 job（状态里的 `cancelled_queued`）；已经在执行的 job 由各自超时/取消机制管理。

`budget.queue_timeout_s` 限定带资源的阶段等待租约的时间。超时的阶段记为 `timed_out`，job 数据里 `error_code` 为 `resource_wait_timeout`，进程从未启动，可以安全重试。

`project.json.resource_policy` 声明资源之间的关系：`requires`（某资源必须与其他资源一起申请）、`implies`（自动追加的资源）、`yields_to`（有其他排队 job 需要某资源时让行）。省略时使用默认策略：`adb_sync` 和 `adb_control` 需要 `board`，自动追加 `adb_transport`，`adb_sync` 让行 `adb_control`。

`infra run --model M` 让模型在同时可运行的多个假设里挑选下一个。发给模型的只有假设 ID、假设文本和已关闭候选的公开门槛摘要，不含终验数值、命令或文件内容；模型不能选择名单之外的项。每次调用记录在 `CAMPAIGN/decisions/`，额度为 `budget.router_calls`。模型出错、返回空或额度用尽时按 `priority` 和注册顺序选择。`--timeout` 限制本次 coordinator 调度时长，不代表取消远端执行。恢复使用原 Campaign 和候选目录。

默认在首个满足约束的候选处完成。`task.json.objective`（例如 `{"metric": "latency_ms", "direction": "min"}`，指标限 `latency_ms/memory_bytes`）开启择优：候选通过终验后 Campaign 继续运行 `on_accepted` 假设，`accepted_candidate` 始终是已通过终验的候选里公开性能测量最优的一个。排序只用框架核验过的公开测量，不使用终验数值。任一候选终验不达标时停止继续调参，保留此前已通过的候选，状态带 `closed` 和 `closed_by`。预算用尽时同样保留已通过的候选。

每个候选的 outcome 记录 `sequence`、`rounds`、`parent` 和公开门槛摘要 `public`。状态里的 `best_candidate` 是迄今最接近目标的候选，未通过终验的也参与比较。公开失败和最终回执保留；归档 outcome 的内容哈希与 lineage，完整资产仍需保存工作区。自动执行跨用户/跨主机的持久服务、持续模型决策或 Skill 自动升级不在当前实现范围。
