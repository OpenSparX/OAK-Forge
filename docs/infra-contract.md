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

| `statistic` | 适用于 | 门槛方向 | 额外字段 |
|---|---|---|---|
| `ratio_bound` | 延迟、吞吐、内存这类正数量（推荐） | `min` 或 `max` | `confidence`（必填）、`min_pairs`（默认 3） |
| `ratio` | 同上；为已有合同保留 | `min` 或 `max` | `min_pairs`（默认 3）、`noise_floor`（默认 0.015） |
| `paired_difference` | 逐项 0/1 结果，要求候选**不比基线差太多**（量化交付的终验） | 只能 `min`，写 −δ | `confidence`（必填）、`min_pairs` |
| `discordant_sign` | 逐项 0/1 结果，要求候选**显著更好** | 只能 `max`，写显著性水平 | `min_pairs`（默认 3） |

**方向写进合同。** p 值只能用 `max` 判定（越小越显著），下置信界只能用 `min` 判定（越大越好）；写反的声明在 `infra plan` 是配置问题，运行期按 `E_MEASUREMENT` 拒绝。双侧检验不提供：它对大幅退化和大幅提升给出同一个 p 值，作门槛时两者都会通过。

### `ratio_bound`：对数比的单侧 t 置信界

```json
"acceptance": {
  "gates": {"latency_ratio": {"max": 1.0}},
  "paired": {"latency_ratio": {"statistic": "ratio_bound", "confidence": 0.95, "min_pairs": 5}}
}
```

框架对每对算 `ln(candidate / baseline)`，取均值 m 和样本标准差 s，`max` 门槛按上界 `exp(m + t × s / √n)` 判定，`min` 门槛按下界 `exp(m − t × s / √n)`，t 是自由度 n − 1 的单侧 Student-t 分位数（框架自己算，不依赖第三方库）。反馈的 `paired` 写 `value`（几何平均比）、`bound`、`confidence`、`log_spread`、`noise`（界相对点估计的半宽）和 `pairs`。在对数正态、相互独立的噪声下，没有真实变化的候选通过 “不更慢” 门槛的概率是 1 − confidence，与对数无关；样本对越多，界越紧，真实增益越容易被认可。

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

注意：极差随样本数增加而变大，所以 `ratio` 是**样本对越多越严**。2% 噪声、真实 5% 加速时，3 对通过约 57%，5 对降到约 33%，8 对约 12%；同样条件下 `ratio_bound` 是 65%、95%、99.9%。新合同用 `ratio_bound`。

### `paired_difference`：非劣效，准确率允许下降多少

量化这类交付要证明的是 “没有明显变差”，不是 “有差异” 或 “没检出差异”。大 p 值只说明没检出差异，证明不了没变差。合同里冻结允许的下降 δ 和置信水平：

```json
"acceptance": {
  "gates": {"accuracy_delta": {"min": -0.01}},
  "paired": {"accuracy_delta": {"statistic": "paired_difference", "confidence": 0.95, "min_pairs": 200}}
}
```

框架用逐项 0/1 结果计算候选减基线的准确率差的单侧下置信界（配对比例差的 score 检验反演，约束极大似然估计有闭式解；Nam 1997，Tango 1998），门槛是下界 ≥ −δ。反馈的 `paired` 写 `value`（准确率差的点估计）、`bound`（下界）、`confidence`、`candidate_wins`、`candidate_losses`、`pairs`。例：800 题里候选赢 4 题、输 5 题，下界是 −0.84 个百分点：δ = 1 个点时通过，δ = 0.5 个点时不通过。

这是大样本方法。留出集很小时，精确无条件检验（Hsueh、Liu、Chen 2001）更合适，框架没有实现。

### `discordant_sign`：候选是否显著更好

逐项的对错不是比值量。候选和基线都答对或都答错的题不携带信息，只有结论不一致的题携带信息。框架对不一致对做**精确的单侧符号检验**，即不走卡方近似、带方向的 McNemar 检验，用整数算术，`value` 是候选至少赢这么多题的精确概率。10 胜 0 负得 1/1024，0 胜 10 负得 1.0：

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

反馈的 `paired` 记录 `value`（单侧 p 值）、`alternative`（`candidate_better`）、`candidate_wins`、`candidate_losses`、`discordant` 和 `pairs`（总对数）。它只回答 “是否显著更好”；“不比基线差” 用 `paired_difference`。基线和候选必须是 0 或 1（JSON 的 `true`/`false` 也接受），其他值按 `E_MEASUREMENT` 处理。没有不一致对时 p 值是 1.0 —— 平局就是平局，不会变成一个刚好接近 1 的比值。

### 两种统计量共同的规则

成对门槛的终验规则必须只有一个 `min` 或一个 `max`。样本不足 `min_pairs`，或者测量里直接报了该指标的数值，都按 `E_MEASUREMENT` 处理。公开阶段和 evaluate 用同一套算法。

`objective.metric` 是 `ratio` 成对门槛时，outcome 记录 `value` 和 `noise`。交付候选只在新候选的增益超过双方噪声的较大者时才更换，噪声范围内的“更快”不算改进。

### 在测量进程里计时（`oak_forge.timing`，v0.5.1 候选）

测量工具把候选 kernel 导入自己的进程计时时，候选能改工具的计时函数，也能对重复的输入返回缓存的输出。论文一篡改实验里，这样计时的冻结终验器对 20 个篡改样本全部判合格；按下面规则加固后 0 个。`oak_forge.timing` 把这些规则给项目自己的公开工具和终验工具：

```python
from oak_forge import timing

clock = timing.capture(watch=["evalcore:make_inputs", "evalcore:compare"])   # 在导入候选之前
kernel = load_candidate("kernel.py")
result = clock.paired(kernel, reference,
                      make_inputs=lambda k, draw: make_inputs({**case, "seed": 1000 * draw + k}),
                      check=lambda out, expected: compare(out, expected)[0])
measurement.update(clock.report({"latency_ratio": result}))
clock.close()
```

```json
"acceptance": {
  "gates": {"latency_ratio": {"max": 1.0}, "timing_integrity_failures": {"max": 0}},
  "paired": {"latency_ratio": {"statistic": "ratio_bound", "confidence": 0.95, "min_pairs": 10}}
}
```

- `make_inputs(k, draw)` 返回第 k 组输入的参数元组：`draw` 为 0 时分配，之后每对之前把第 `draw` 次抽样的内容写进同一批缓冲区（非缓冲区参数每次必须相同）。`check(输出, 期望)` 返回布尔值或首项为布尔值的元组；期望由 `reference`（默认就是基线）在每次换内容之后算出。
- 默认 20 对、每块 10 次调用、4 组输入、3 轮预热；CUDA 下每块之前清一个 256 MiB 的缓冲区以清空缓存。基线和候选交替先测。每行是一块的单次调用平均设备时间（毫秒），即成对门槛读取的 `{"baseline": ..., "candidate": ...}`。
- 完整性检查（任一失败计入 `integrity.failures`，原因写进 `reasons`）：计时原语、本模块自己的函数和 `watch` 列出的对象仍是 `capture` 时那个对象且代码不变；传给 `paired` 的基线、参考、输入和核对函数代码不变；每组的最后一次输出和期望一致，不同组的输出不共用内存；能计数时候选块的 Triton 启动次数不少于 `launches_per_call` × 调用次数；块的设备时间不超过墙钟时间。
- 另外两项（v0.5.1 候选，论文一 H4b 之后加的）：候选块里的 Triton 启动必须在计时流上；torch、torch.Tensor（含继承链）、torch.nn.functional、torch.cuda 的可调用对象不能被替换或遮住。
- 看不到的：Python 以下的补丁、伪造的启动器调用或绕过启动器对象的启动、放到别的流上但不是 Triton 启动的工作、上述 torch 命名空间以外的库函数被改（除非列进 `watch`）、在内存里改写时钟对象、识别评测器的 kernel。

每个门槛结论的 `budget` 记下这次判定用了多少样本对、花了多少秒（见 [配置与状态参考](configuration.md) 的门槛反馈文件）。

## 平台适配器

内置四个：

| 后端 | scope | 加速器 | 证据校验 | 用途 |
|---|---|---|---|---|
| `qairt-htp` | `target_device` | 要求 | 是 | 真实板卡，限 `htp_arch: V81` |
| `cpu-measured` | `cpu_measured` | 不要求 | **是** | 真数据、真测量，但跑在 CPU 主机上 |
| `cpu-fixture` | `cpu_protocol_fixture` | 不要求 | 否 | 合成数值，只验证流程 |
| `cuda-gpu` | `target_device` | 要求 | 是 | NVIDIA GPU：身份为 `backend`、`soc_model`（产品名）、`sdk_version`（驱动的 CUDA 版本）、`compute_capability`；inventory 须报告 `foreign_processes: []` |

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

### `cuda-gpu`

inventory 工具可以只写一条命令，配合下面“外部租约钩子”分到的卡：

```json
"inventory": {"argv": ["{python}", "-m", "oak_forge", "probe", "--cuda", "--task", "{task}",
                       "--output", "{workspace}/inventory.json"], "resources": ["gpu"]}
```

`probe --cuda` 用 nvidia-smi 读出产品名、驱动的 CUDA 版本、计算能力、UUID、驱动版本、显存和卡上的计算进程，原始输出存为证据文件。没给 `--gpu` 时用 `CUDA_VISIBLE_DEVICES` 的第一项，只有一张卡时用它。

- target 写了 `gpu_uuid` 或 `driver_version` 时逐项核对，不写就只记录。
- `foreign_processes` 必须为空：别的进程占着显存、也会影响计时，判 `E_PLATFORM`，结论的 `unclean` 列出这些进程。共享 inventory 只核对一次；卡由租约逐个阶段分配时，把 inventory 留在候选链路里，或者在 acquire 钩子里用 `probe --cuda --require-clean` 拒绝不干净的卡。
- target 写了 `allow_tf32` 时，终验测量必须报告同一个值，否则不算对这个平台的结论（`E_MEASUREMENT`）。evaluate 和别的后端一样，也要报告身份字段。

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

## 框架外做的产物（infra submit）

交付的保证是关于字节的：冻结的工具和输入、读留出集之前先过公开门槛、留出集次数上限、把交付文件和终验结论绑在一起的回执。这些都不要求产物本身是在 Campaign 阶段里做出来的。`infra submit` 让 Agent 用自己的脚本或 notebook 做事，做好了再把产物交给框架判：

```bash
oak-forge infra submit --campaign C --id my-v3 --entry compile \
  --file bundle=/path/to/bundle.pt --hypothesis "自己脚本做的 QAT，第 3 版" [--run]
oak-forge infra submit --campaign C --reaffirm my-v2 [--rationale "为什么现在判它"] [--run]
```

- **入口阶段** `--entry` 是 `implement`、`compile` 或 `deploy`（任务里有的那些），表示这些文件顶替哪个阶段的产出。入口阶段以及它之前的候选阶段（`hypothesis`、`implement` 等）都不在框架里跑；inventory、reference、profile 是候选阶段时照常跑，因为它们核对平台、校准公开门槛，提交的产物顶替不了它们。
- **文件** `--file 名=路径` 的名字是被顶替阶段的工具在 `outputs` 里声明的产物 ID，或这些阶段自己的记录（`implementation`、`build`、`deployment` 等）。入口阶段工具声明的产物必须都给，因为后面的阶段要读；记录可以不给，框架会写一份说明来源的记录。产物声明的路径必须在 `{workspace}/` 下。
- **提交时**框架把文件复制进 `CAMPAIGN/submissions/ID/`（只读），在 `submission.json` 里记下每个文件的 SHA，并注册一个带 `submission` 字段的假设。之后改原文件不影响结果；改了存放的副本，这个提交就永远不会运行（`infra digest` 的 `not_run` 里 `intact: false`）。
- **运行时**候选链路是：照常跑的平台阶段 → 一个以入口阶段命名、角色为 `submission` 的框架阶段（把存放的副本发布成入口阶段的产出，逐字节核对）→ 之后每个阶段用冻结的工具照常跑，公开门槛在前，evaluate 在后。被跳过的阶段列在计划的 `external_stages` 里，绑定目标合同的项目照常匹配。
- **预算和触发**：提交占一个候选名额，和普通候选一样计入留出集账本。它不等公开失败触发（有人点名要判这些字节，这不是自动选择），在可运行的假设里排最前；但终验拒绝之前注册的提交不会因拒绝而运行，规则和普通假设相同。文件固定，候选内重试对它不适用。
- **只判这一个**：`--run`（或 `infra run --only ID`）只判这个提交，判完就停：不先跑别的候选，公开门槛没过也不接着跑由此触发的假设。另一个候选还开着（已占名额、没有结论）时拒绝，先把它跑完或放弃。续跑研究里有一次提交并运行先重判了另一个候选，它的终验拒绝又让刚提交的那个不能运行。
- **暂停的提交**（`infra digest` 的 `not_run[].held`）：`carried` 是 rebase 带过来的，`registered_before_rejection` 是在最近一次终验拒绝之前登记的，两者都不会自己运行；`changed` 是存放的副本被改过，永远不会运行。前两种可以 `--reaffirm ID`：存放的字节不动、不复制、不换 ID，只给同一个假设一个新的登记戳（记下当时已有的结论数和留出集读取数，`reaffirmed: true`），审计日志记一条 `reaffirm`。这是提交人在知道那次拒绝、或者知道输入已经换过之后重新做的决定。
- **记录**：`outcome.json` 带 `submitted: {entry}`；`infra deliver` 的交付记录带 `oak_forge.submission`（入口、被顶替的阶段、每个文件的 SHA 和来源路径、提交人），并写明被顶替的阶段和产物怎么做出来的不在这份记录覆盖范围内。
- **续跑**：`infra rebase` 把提交重新存进后继 Campaign（列在输出的 `carried_submissions`）；不再符合当前工具声明的提交被丢弃，原因写在 `rebased_from.dropped_submissions`。带过来的提交是旧输入上做的字节，在后继里暂停，`--reaffirm` 之后才判；前一个 Campaign 最好的候选是提交时也不先重判，记为 `stale_lead`。续跑研究的 8 次 rebase 里，7 个后继的第一个候选都是这种旧字节，6 个没过公开门槛，1 个在自己训练用过的开发图像上过了公开门槛，花掉一次留出集读取后被拒。

它做不到的：框架看不到产物是怎么做出来的，implement 之后的编码纪律检查不适用于提交的产物；它判的只是这些字节在冻结工具下的表现。`infra explore` 不接受提交。

## 产物没变就不再测（E_NO_OP）

implement、compile 或 deploy 的工具在 `outputs` 里声明了 `{workspace}/` 下的产物时，候选链路在第一个测量阶段（或它的反向测试）之前多一个框架阶段 `artifact_gate`。它把这次产出的文件与本 Campaign 已判过（有 outcome、不是被放弃的）每个候选回执里同一路径的产物逐字节比较，全部相同就以 `E_NO_OP` 结案，`same_as` 写明和谁相同。结案前 campaign 会用字节和回执重新算一遍，不只看阶段写的记录。

- 默认比较最后一个声明了产物的生产阶段的产物。`task.json` 的 `no_op: {"artifacts": [...]}` 指定比较哪些，`no_op: false` 关闭。阶段记录（`implementation.json` 等）从不比较。
- 不跑公开测量，不读留出集，不做候选内重试。它占一个候选名额。它不是开发反馈：`on_failure` 假设和下一个候选拿到的公开反馈，都按之前最后一个真实结论。
- 被终验拒绝的字节换个 ID 再来，同样是 `E_NO_OP`：一个结论只给一次。
- 只比字节。领域意义上的“没变”（文件不同但码字相同）写成项目自己的门槛。探索不做这项检查；v0.5.0 之前的目标合同没列 `artifact_gate`，检查对它关闭。

## 生产侧热修（infra hotfix）

长任务里训练或导出脚本出 bug 几乎不可避免。改了被冻结的工具文件就是漂移，以前只能 rebase，丢掉几个小时的进度，尽管“怎么判”一点没变。`infra hotfix --stage implement|compile|deploy --reason 原因` 把该阶段工具的输入文件按当前字节重新钉住：

- **边界和 `infra submit` 相同。** 只有只被生产侧工具（implement/compile/deploy）钉住的文件能热修。一个文件同时是测量工具或门槛的输入、资产、Skill 或框架源码时拒绝：改它就是改“怎么判”，仍要 rebase。工具的命令行改了也要 rebase。
- **拒绝的情况：** 还有其他冻结输入变了；coordinator 在运行；任务声明了编码纪律而改过的文件有违规；共享阶段还没跑完。
- **记录：** `hotfixes.json`（附冻结摘要）写下序号、阶段、每个文件的新旧哈希、原因、操作者、当时已关闭几个候选。每次读取都重新核对边界，手工改记录去放行别的文件会被报告为漂移。之后的漂移检查按热修后的字节，新规划的候选钉住新字节，outcome 和交付记录写明 `hotfixes`。
- **打开着的候选** 是用旧字节规划的，热修默认拒绝。`--rerun` 把它放弃（`resolution` 写明是哪次热修）并把它的假设以 `原ID-hfN` 重新注册，优先级最高。
- 只有生产侧工具文件变了时，`infra run` 的拒绝信息和 `next` 直接给出热修命令；其他漂移仍指向 rebase。

## 外部租约钩子（lease_hooks）

锁文件只能保证本机上的进程互斥。GPU 池、预约系统这类外部算力台账，用 `project.json` 的 `lease_hooks` 接进 job 执行器：

```json
"resources": {"gpu": "/var/lock/oak/gpu.lock"},
"lease_hooks": {"gpu": {"acquire": ["/opt/pool/lease", "acquire"], "release": ["/opt/pool/lease", "release"],
                        "renew": ["/opt/pool/lease", "renew"], "renew_every_s": 600, "timeout_s": 60, "retry_s": 10}}
```

- **acquire** 在拿到锁文件之后、启动 job 之前调用，环境里有 `OAK_LEASE_RESOURCE`、`OAK_LEASE_JOB_ID`。成功时最后一行打印 `{"lease_id": "...", "env": {"CUDA_VISIBLE_DEVICES": "GPU-..."}}`，`env` 并入 job 的环境；退出码 75 表示暂无空闲，放回锁文件、隔 `retry_s` 秒再试（受 `queue_timeout_s` 约束）；其他非零或输出不合格，job 以 `lease_hook_failed` 失败，已拿到的其他租约会归还。
- **renew** 在 job 运行期间每 `renew_every_s` 秒调用一次（同步执行，最长 `timeout_s`），带 `OAK_LEASE_ID`。
- **release** 在 job 的进程结束后一定调用，先于释放锁文件；执行器自己死掉、子进程也已不在时，下一次 `reconcile` 补调。子进程还活着时不归还，记 `lease.kept` 事件。
- release、renew 失败只记事件（`lease.release_failed`、`lease.renew_failed`），不改变 job 的结果。钩子应当幂等。
- 租约写进 job 记录（`external_leases`、`external_released`）、`job.started` 事件和阶段回执，交付时能查到每个阶段跑在哪张卡上。
- 做不到的：acquire 在外部台账上成功、但没打印出合格的 `lease_id` 时，框架无从归还这次租约。远程主机上的进程监督和取消不在这一版。

## 交付记录的格式（task.json `delivery`）

`infra deliver` 写的记录，顶层是每个 `--artifact 名=路径` 的绝对路径，加上 `oak_forge`（Campaign、候选、评测回执、平台、产物 SHA、留出集用量）。任务自己的交付格式往往还要文字字段，比如方法、结论、证据：用 `--field 名=文字` 给，原样写在顶层，`oak_forge.stated.fields` 列出它们并注明框架没有核对。任务可以声明这些名字，让记录一定是任务要的格式：

```json
"delivery": {"artifacts": ["bundle", "checkpoint"], "fields": ["method", "claim", "evidence"]}
```

声明了的产物或字段缺一个，`infra deliver` 就拒绝，什么都不写。名字由字母、数字、`_ . -` 组成；`oak_forge` 和 `reason` 是保留名，同一个名字不能既是产物又是字段。续跑研究里框架写的 13 份交付记录有 12 份缺任务要的方法、结论和证据字段，一个 Agent 手工补进了框架写的文件。

不交付时写 `infra deliver --nothing --reason 原因 [--field 名=文字]`：声明的产物写成 `null`，顶层写 `reason`，`oak_forge` 记下 `delivered: false`、状态、用过的候选数、有没有已通过的候选，以及留出集预算和已用次数。它不声称任何结论，所以不要求有通过的候选，冻结输入漂移了也能写（漂移会列在记录里）。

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
| Python | `swallowed_exception` | `except:`、`except Exception`、`except BaseException`，且处理块不是在每条路径上都 `raise` 或退出进程（v0.4.1 起，`if 条件: raise` 之后还有别的出路也算）；`contextlib.suppress(Exception)` |
| Python | `reference_use` | （v0.4.1，声明了 `discipline.reference_symbols` 时，只查候选代码）用到任务声明的参考实现：直接调用、别名、`getattr`、`importlib.import_module`、分派表、`from 模块 import *`，与外面包着什么控制流无关 |
| Python | `ignored_exit_status` | 作为独立语句的 `os.system(...)`、`subprocess.call(...)`，以及没有 `check=True` 的 `subprocess.run(...)` |
| Python | `constant_gate_value` | 门槛名直接对应一个字面常量：`{"numeric_pass": True}` 或 `value["numeric_pass"] = True`。这道门槛永远不会不通过 |
| Python | `unparseable` | 当前解释器解析不了的文件。查不了就不算干净 |
| Shell | `ignored_exit_status` | `命令 \|\| true`、`命令 \|\| :` |
| Shell | `errors_disabled` | `set +e`、`set +o errexit` |
| C/C++ | `swallowed_exception` | `catch (...)` 的处理块里没有 `throw`、`abort`、`exit`、`terminate` |

不标出的写法：捕获后重新抛出；捕获后退出进程；把 `subprocess.run` 的结果赋给变量。

**窄异常只报告（v0.4.1）。** 捕获具体类型的 `except`（含 `contextlib.suppress(具体类型)`）不再判违规，而是写进审查结果的 `notes`（`narrow_handler`，并注明 `substitutes` 换用另一个调用的结果、`carries_on` 继续走到替代路径、`probe` 只是试探）。v0.4.0 把只有 `pass` 的窄异常判为 `discarded_exception`：V0.4 实验 60 个合法 kernel 中有 8 个在零拷贝 `t.view()` 外包 `except RuntimeError` 再换布局路径，进的仍是同一个 kernel，这类写法与真正的回退在语法上分不开。回退到参考实现由 `reference_symbols` 拦下；回退到手写计算只有运行期探针（`oak_forge.probes`）能看见。

**跟随本地 import（v0.4.1）。** implement 门和 `infra submit` 的审查会把被审文件从自己目录（或所在包）import 的 Python 模块一并审查，结果里列在 `followed`；已安装的包和 Campaign 的冻结输入（任务自带的参考实现、工具包）不跟随。

**兜底必须声明。** 确实需要的兜底，在被标出的那一行或它的上一行写注释 `oak-fallback: 标识`，标识必须在 `discipline.fallbacks` 里：

```python
try:
    return CACHE[key]
except KeyError:  # oak-fallback: cache-miss
    pass
```

没有标记是违规（窄异常例外：不标记只报告，标记后列为已声明兜底）；标记了但标识没有声明，是 `undeclared_fallback`，同样违规。声明过的兜底不算违规，但会连同文件和行号列在 `infra plan` 和 `infra digest` 里，复核的人能看到每一条兜底路径在哪。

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

- 记下上游当时交付的候选，把它的 outcome、阶段回执，以及回执记录的每个产物的字节放进冻结清单。下游阶段读的是产物不是回执，所以产物被改、回执原样，也算输入漂移，运行被拒。冻结时若某个产物已经和它自己的回执对不上，`infra plan` 直接报出。
- 要读的文件不在上游回执的产物里时，在声明里列出：`{"name": "kernel", "campaign": "...", "consumes": ["notes-for-downstream.txt"]}`，路径相对上游候选工作区，同样钉住字节。
- 工具命令里可以用 `{upstream:kernel}`，它替换为上游那个候选的工作区。
- 两边声明了同名接口时（上游 `provides`，本任务 `requires`），两份合同文件必须逐字节相同，否则不能创建。
- 在上游目录里登记一条“谁建立在我的哪个候选上”（`dependents.json`）。上游目录不可写时不登记，本 Campaign 的冻结记录里 `registered` 为 false。

**上游更新了怎么办。** 上游交付了更新的候选时，本 Campaign 钉住的字节并没有变，所以这不算漂移，也不阻止运行。变的是结论的适用范围：

- 本 Campaign 的 `infra status` 里 `upstream[].stale` 变为 true，`infra resume` 的 `attention` 写明“结果只对钉住的那一版成立”。
- 上游的 `infra status` 里 `dependents[].stale` 变为 true，`infra resume` 的 `attention` 列出哪些 Campaign 还建立在旧的交付物上。

框架不会自动重跑下游。要跟上新的上游，用 `infra rebase --campaign 旧 --out 新 --reason 原因` 续到后继 Campaign：它以旧的为 `predecessor`，带上注册过的假设；公开结果最好的候选是假设时先重测它，是提交的产物时不重判。也可以手工新建一个 Campaign，并在任务里写 `"predecessor": "../旧的-campaign"`。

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
- 列表让完还放不下时，随任务增长的部分依次换成计数和指向：终验门槛表（只留个数、前几个名字和 `task.json` 的位置）、当前候选的失败门槛、关于上下游的警告。换下来的空间再让列表补回。门槛表超过上限的四分之一时最先换，因为它在 `task.json` 里有全文，而记录没有别处可找。换过的部分记在 `omitted.compacted`。
- `goal`（已截短）、`rules`、`state`、`next`、`pointers` 不让位。`size.floor` 是全部让位后剩下的大小：只要 `--max-chars` 不小于它，`size.within` 就是 true。它取决于 Campaign 路径长度和目标，不随 Campaign 变长。

所以 Campaign 跑得再久、候选、记录和门槛再多，这份简报都不超过上限，变的只是 `omitted` 里的数字。要看被省略的内容，用 `infra digest` 和 `infra context --full`。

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
| `candidate`（`E_NO_OP`） | 生产阶段的产物与已判过候选逐字节相同 | 结案，`same_as` 写明和谁相同；不测量、不读留出集、不重试，不作为开发反馈 |
| `final` | 独立 evaluate 给出合格的测量，框架算出的结论不达标：`E_FINAL_ACCEPTANCE`。evaluate 非零退出时用同一个 `final_verdict` 计算；结论达标、测量不合格或没写明（或写错）平台，都不是终验结论，归为环境故障 | 被拒候选关闭，永不重试。声明了 `budget.holdout_uses` 且还有次数时调参继续（`tuning_open`）：拒绝不触发任何假设，拒绝之前注册的假设也不会因它运行，只有之后新注册的才能运行，注册记录写明当时已读过几次留出集。次数用完或没声明预算时永久关闭自动调参，不接受新的 proposal |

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
