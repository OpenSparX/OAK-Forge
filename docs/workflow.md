> v0.3.0 默认使用领域 Campaign，见 [领域合同](infra-contract.md)。本文描述底层 workflow 接口；旧五角色项目须用 `init PATH --template cpu-fixture` 生成。

# 工作流合同

manifest 是 JSON，`schema_version` 为 1，`stages` 为非空数组。参考可直接运行的 `examples/cpu-demo.json`。

| 字段 | 含义 |
|---|---|
| `max_parallel` | 同时处于活动状态的阶段上限，默认 1，最多 16 |
| `max_router_calls` | 可选模型 Router 的累计调用额度，默认 20 |
| `device_serial` | 本工作流的设备身份标签；运行真实设备时显式填写 |
| `resources` | 资源名到绝对锁文件路径；不同 workspace 要共享同一实际资源锁 |
| `skill_roots` | 显式本地 Skill 目录或单个 SKILL.md 文件 |
| stage `id` | 唯一阶段 ID，最多 64 字符，不允许路径分隔或 `.`/`..` |
| `role` / `summary` | 职责与简短描述；不建立权限边界 |
| `needs` | 需要通过回执核验的阶段 ID |
| `argv` / `cwd` / `env` | 注册的进程参数；argv 是数组，没有隐式 shell |
| `env_passthrough` | manifest 顶层或阶段内的环境变量名列表。阶段只继承基础白名单和这里列出的变量，末尾 `*` 匹配前缀，`["*"]` 恢复全部继承 |
| `stdout_output` | 某个已声明 output 的 ID。该输出取自进程输出最后一行的 JSON 对象，由 coordinator 写入文件 |
| `queue_timeout_s` | 阶段等待资源租约的最长时间。超时记为 `timed_out`，进程从未启动 |
| `resource_policy` | manifest 顶层。资源关系 `requires/implies/yields_to`，省略时使用默认的 ADB 设备规则 |
| `inputs` | 只读文件 `{path, sha256?}`；冻结时补齐并验证 SHA |
| `outputs` | workspace 内的 `{id, path}` 文件；成功后完整哈希并注册 |
| `resources` / `timeout_s` | 本阶段资源集合与运行超时，默认 7200 秒 |
| `retries` | 0 到 5，默认 0。工具可安全重复时，非零退出或超时后自动用新 attempt 重试；evaluator 阶段不可设置 |
| `acceptance` | 仅 evaluator 阶段可用，包含 measurements 路径和 contract |

支持 `{workspace}`、`{python}` 字面量替换。其他模板变量不做隐式展开。工具源码、模型清单和输入数据应声明进 `inputs`；生成数据通过上游输出回执绑定。编译器/SDK 的完整供应链与环境指纹由项目额外采集，输入哈希不代表整个环境已固定。

验收合同示例：

```json
{"gates": {
  "correctness": {"min": 0.99},
  "state_exact": {"equals": true},
  "full_htp": {"equals": true},
  "ttft_seconds": {"max": 5.0},
  "decode_tokens_per_second": {"min": 5.0}
}}
```

measurements 必须是同一阶段声明的输出。缺字段或 NaN/Inf 会拒收；JSON 数字 1 不会冒充布尔 true。验收工具不推断测量可信性，不会自动生成真实 NPU 分数。

冻结后修改 DAG、Skill 或输入，运行会停止。已登记输出变化也会停止。协调器在第一个 tick、每 300 秒和报告完成之前完整重读这些文件；其余 tick 在文件的 inode、大小、mtime、ctime 都未变时不重读字节。kernel 在每个 job 启动前始终完整哈希冻结输入。查看已漂移工作区的历史用 `oak-forge context --allow-drift`，交接里会带 `integrity.drift`。修改实现使用新 workspace/候选，旧失败记录保留。底层版本 API 可经 `oak-forge jobs --root WORKSPACE/runtime --help` 查看。

环境故障排除后，可以在同一 workspace 重试阶段：`oak-forge retry --workspace W --stage S --reason R`。该阶段和已经运行的下游阶段获得新的 attempt，旧回执和输出移入 `attempts/STAGE/aN/`，重试记录在 `attempts.json`。阶段进程仍活着时拒绝重试；被 evaluator 拒收的结果及其上游不可重试。领域 Campaign 的工作区用 `infra retry-stage`。

失败时停止调度新阶段，已经运行的独立阶段不会被偷偷取消。`--timeout` 是 coordinator 本次运行的时间上限，不等于所有任务累计工程预算；单任务 `timeout_s` 另行生效。

Worker 输出不能覆盖 workflow.json、freeze.json、result.json、attempts.json、coordinator 文件或 runtime/receipts/decisions/attempts 内部状态。`goal` 可提供项目任务目标；context 导出会包含 goal、阶段与已有上游回执。
