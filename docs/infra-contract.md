# 领域合同与候选协议

## 冻结与身份

`infra start` 读取四份项目 JSON，验证配置后创建 Campaign。冻结 task、工具输入、资产清单、Skill 正文/元数据/resources 和已安装框架 Python 源码 SHA。工具二进制、SDK、模型资产由项目在 inputs 或资产验证 Worker 中明确绑定。`connection_label` 仅为连接别名；inventory 比较实际 `backend/soc_model/sdk_version/htp_arch/backend_version`。

`task.json.measurement_protocol` 至少包含 `workload_identity`、`latency_scope`、`memory_scope`。项目应增加数据集、shape、误差指标、预热/重复次数、聚合方法、设备电源/温度、并发与放置证据定义。协议整体 SHA 必须出现在测量中。参考资产清单同时约定公开诊断数据与独立验收数据；不得用终验反馈做自动修复。

`task.json.acceptance.gates` 包含 `numeric_pass/state_exact/accelerator_coverage` 的严格布尔相等门槛，以及 `latency_ms/memory_bytes` 的数值规则。真实平台前三项要求 true，CPU 样例加速器覆盖要求 false。额外项目指标也由最终验收检查。误差容限、完整状态/IO 规则在引用合同与验证器中定义，不能用未测量的 true 代替计算。

## tools.json

每个领域阶段有 `argv: [string,...]`。可选字段：`inputs: [{path,sha256?}]`、`outputs: [{id,path}]`、`resources: [resource_name,...]`。工具输入相对项目根目录解析；省略 SHA 时冻结实际字节。阶段超时来自 task budget。

占位符：`{python}` 当前解释器、`{project}` 项目绝对路径、`{task}` 冻结任务、`{proposal}` 当前假设、`{workspace}` 当前候选工作区。命令在工作区以前台进程运行。不要在 argv 放凭据或使用失管后台进程。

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

用 `oak_forge.runtime.kernel.sha(task['measurement_protocol'])` 计算协议 SHA。quality 只要求 numeric/state；performance 只要求 latency/memory；evaluate 必须有五项。inventory 也需要 scope、protocol 和 evidence。真实证据必须为当前工作区内的普通文件，SHA 正确；阶段回执同时登记其字节身份。SDK 日志、参考比较输出、profile 等证据内容由独立实现核验，不能用任意空文件证明硬件执行。

## 迭代与错误分类

hypotheses 每项为 `id/hypothesis/technique/parameters/on_failure`。ID 不可复用；parameters 不可含执行或验收覆盖项。初始候选 `on_failure: []`；后续候选可绑定 `E_NUMERICAL/E_STATE/E_PERFORMANCE`。

只有框架公开门槛产出的反馈，且 task、候选、measurement SHA 和重新计算的门槛一致，才可选择匹配策略。`E_PLATFORM/E_MEASUREMENT/E_COMPILE/E_DEPLOYMENT/E_TOOL` 停止自动探索，保留原始回执。分类表示失败边界，不替代根因分析。独立 evaluate 的任何失败均关闭自动调参，`E_FINAL_ACCEPTANCE` 不接受新的 proposal。

修复编译驱动、运行环境或冻结资产后，创建新 Campaign 并关联旧故障证据。当前接口不自动重置失败 job，也不通过新 proposal 重放一个效果不确定的部署；先确认外部状态。若需要继续使用原始外部产物，由项目显式校验其身份并注册只执行剩余效果的工具，仍保留旧失败。

Campaign 持久化创建时间和已创建候选数；重启不重置预算，离线时间计入 wall budget。预算耗尽不启动新候选；已启动 job 由各自超时/取消机制管理。`--timeout` 限制本次 coordinator 调度时长，不代表取消远端执行。恢复使用原 Campaign 和候选目录。

成功只记录首个满足约束的候选与经验草稿。公开失败和最终回执保留；归档 outcome 的内容哈希与 lineage，完整资产仍需保存工作区。自动执行跨用户/跨主机的持久服务、持续模型决策或 Skill 自动升级不在当前实现范围。
