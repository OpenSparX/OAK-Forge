# OAK-Forge

**面向推理加速、算子开发和编译部署的 Agent 框架。**

OAK-Forge 将领域 Skill、可接入编程 Agent 的 Worker、持久执行与独立验收组成一条优化闭环。任务输入是工作负载、目标加速器、数值/状态合同和资源预算；输出是带证据的候选实现、验收回执与可复核的经验草稿。

v0.3.0 以 C2 的持久运行时为底座，吸收 A 的编程探索能力与 B 的领域知识、合同和诊断方法。首个领域适配接口面向 **Qualcomm QAIRT / HTP V81**；SA8397 是首个目标接入方向，真实 SoC、SDK 和板端运行时身份必须由项目确认。框架不包含特定模型、厂商 SDK、设备固件或已编译模型资产。

这是工程预览版。发布验证覆盖 CPU 协议、安装和进程故障恢复；历史 A/B/C 结果不等于本版本已完成设备基准，也不能据此宣称通用 SOTA。

## 解决哪些任务

| 任务类型 | 工作重点 | 需要交付的证据 |
|---|---|---|
| `inference_acceleration` | 导出适配、量化、图优化、状态与推理链路 | 参考一致性、状态合同、实际放置、端到端性能 |
| `operator_development` | 算子实现、融合、布局、分块与访存优化 | 边界 shape、误差、算子性能及图级收益 |
| `compiler_deployment` | 编译参数、上下文生成、运行时兼容与部署 | 构建日志/产物身份、实际设备加载、正确性与性能 |

这三类任务共享数值、状态、平台和测量约束。无状态算子的 `state_exact` 表示明确验证了无隐藏状态/副作用，不是填入一个未经验证的 true。

## 架构与迭代

```mermaid
flowchart TD
  T[领域任务与冻结合同] --> S[Skill 适用性路由]
  S --> C[持久 Campaign 控制器]
  C --> W[领域 Worker: 编程 / 编译 / 部署 / 验证]
  W --> R[执行运行时: 租约 / 消息 / 回执 / 恢复]
  R --> P[公开数值与性能门槛]
  P -->|公开失败 + 已注册策略 + 剩余预算| C
  P -->|公开通过| E[独立终验]
  E -->|通过| D[候选证据与经验草稿]
  E -->|失败| H[保留现场并复核]
```

默认阶段：`inventory → reference → profile → hypothesis → implement → compile → deploy → public_quality → public_performance → evaluate`。编译部署任务省略 `implement`。平台清点和两项公开验证之后均有框架门槛。新项目的 `inventory`、`reference`、`profile` 在 Campaign 级只运行一次，每个候选从 `hypothesis` 开始（`task.json.shared_phases`）。

- **探索层（A）**：实际编程 Agent 在注册 Worker 内提出和实现方案；假设包含技术、参数和可证伪的目标。框架不假定所有 Agent CLI 使用同一参数协议。
- **知识层（B）**：按任务/平台元数据选择 Skill，按阶段注入上下文；先固定合同、找首个偏差，再优化。缺少适用性元数据的旧 Skill 进入待核对队列。
- **执行层（C2）**：冻结输入和工具身份、持久 job、独占资源、控制/观察消息、命令回执与重启恢复。关闭聊天后，已启动的 Linux coordinator/Worker 可以继续执行。
- **评测层**：开发集反馈可驱动已注册的下一候选；独立终验结果不会进入自动调参。验收门槛、目标和参考资产跨候选保持固定。

Campaign 当前执行预注册的候选策略，遇到合格的公开失败类型再选择下一项。**协调器本身不生成源码，也不自动发明新策略**；新策略由工程师或外部编程 Agent 通过 `infra propose` 注册。已有可选 LLM Router 只在底层 workflow 中选择已注册阶段，不应被描述为自主研发系统。

## 安装与首次运行

运行要求：Linux、Python 3.10+、可用 `/proc` 和可靠 POSIX 锁；运行时无第三方 Python 依赖。macOS 可安装、生成项目和查看计划，执行任务需转到 Linux。请使用当前产品分支或 Release 包：

```bash
git clone --branch codex/agent-framework-product git@github.com:OpenSparX/OAK-Forge.git
cd OAK-Forge
python3 -m venv .venv
. .venv/bin/activate
python -m pip install .
oak-forge doctor
```

先跑 **CPU 协议样例**，无需模型、GPU、ADB 或 API Key：

```bash
oak-forge init ./operator-demo --kind operator_development --fixture
oak-forge infra plan --project ./operator-demo
oak-forge infra start --project ./operator-demo --campaign ./operator-run
oak-forge infra run --campaign ./operator-run
oak-forge infra status --campaign ./operator-run
oak-forge infra context --campaign ./operator-run
```

预期：`baseline` 在公开数值门槛失败，`repair-numerics` 通过，Campaign 返回 `completed`、`accepted: true`。两个候选及其失败/成功证据均保留。样例使用整数运算和 CPU Python 计时，只验证工作协议；final 的 CPU 性能值沿用公开计时，不构成独立硬件性能评测。

## 接入真实推理 Infra 项目

```bash
oak-forge init ./my-infra --kind inference_acceleration
oak-forge infra plan --project ./my-infra
```

默认生成 QAIRT/V81 模板，未配置字段会阻止 `infra start`，不会猜测设备、SDK 或命令。

| 项目文件 | 配置内容 |
|---|---|
| `task.json` | 实际目标/SDK、工作负载/精度/IO 合同、资产身份清单、测量口径、固定验收阈值、候选与时间预算 |
| `tools.json` | 各阶段前台命令、工具输入、生成产物、资源租约 |
| `hypotheses.json` | 初始候选及允许使用公开失败反馈触发的候选 |
| `project.json` | 本地 Skill 根目录、外部 Skill 的适用性元数据映射、资源锁配置 |
| `AGENT_TASK.md` | 给接手 Agent 的领域任务说明 |

每个文件的全部字段、占位符和默认值见 [配置与状态参考](docs/configuration.md)。

真实项目需要 `workload`、`reference`、`io_contract` 三类资产清单。清单中应列出实际文件 SHA、输入/输出/状态及数据集身份；外部模型/SDK 大文件由项目管理，不进框架仓库。工具脚本及它依赖的静态文件须列入 `inputs`；候选生成的源码/二进制须列入阶段 `outputs`，框架才会验证其不可变身份。

框架冻结已列出的文件，不递归验证资产清单内部引用。项目 Worker 必须核对清单中的每个实际文件，并将验证证据写入阶段输出。详细字段和输出协议见 [领域合同](docs/infra-contract.md) 与 [V81 接入](docs/npu-adapter.md)。

配置完成后：

```bash
oak-forge infra start --project ./my-infra --campaign ./run-001
oak-forge infra run --campaign ./run-001 --detach
oak-forge infra status --campaign ./run-001
# 在具体候选中获取本阶段的冻结上下文
oak-forge context --workspace ./run-001/candidates/baseline --stage implement
```

`infra status` 在冻结输入漂移或框架升级后仍可读取历史，并在 `integrity` 中列出漂移项；续跑需要输入完好。

后台回执只表示 coordinator 已启动。主机、进程监督和存储仍需项目保障；本框架不提供跨主机高可用或真实 NPU 抢占。重启时在原路径运行 `infra run`；已完成阶段不重放，未知外部效果先复核。

新增公开失败修复策略示例：

```json
{
  "id": "layout-v2",
  "hypothesis": "减少布局转换，保持同一误差与状态合同",
  "technique": "layout_fusion",
  "parameters": {"tile_size": 64},
  "on_failure": ["E_PERFORMANCE"]
}
```

```bash
oak-forge infra propose --campaign ./run-001 --file ./proposal.json
oak-forge infra run --campaign ./run-001
```

参数不得覆盖命令、目标、参考、预算或验收。公开数值/状态/性能失败可匹配策略；编译/部署错误、失联和未知效果需要诊断，不盲目切换优化策略。这类故障不关闭候选：排除后用 `oak-forge infra retry-stage --campaign ./run-001 --reason "..."` 在原 Campaign 重试该阶段，确认候选不可行时用 `infra resolve --action abandon-candidate` 放弃它。终验失败后该 Campaign 关闭自动调参，不能通过 `propose` 用终验数据修复。新的独立评测需要重新设计且保留历史结果。

## Skill 库

内置六个可迁移 Skill：

| Skill | 用途 |
|---|---|
| `npu-inference` | 推理链路、参考基线、状态与放置 |
| `operator-engineering` | 算子合同、实现空间、微基准和集成 |
| `inference-profiling` | 瓶颈、计时/内存口径、性能假设 |
| `numerical-validation` | 首个偏差定位、完整输出和状态比较 |
| `qairt-v81-workflow` | 实际平台/SDK、编译产物、板端部署 |
| `experiment-recovery` | 外部效果确认、分阶段恢复和归档身份 |

这些方法提炼自本地领域经验；完整私有 Skill 库及特定模型配方不随产品分发。每个 Skill 的 `oak-skill.json` 声明任务、平台、阶段和所需上下文。可通过 `project.json.skill_roots` 接本地库；不能修改旧库时，用 `skill_metadata` 按 Skill 名映射项目内 sidecar。名称重复会报错。正文、元数据及显式 resources 均纳入冻结 SHA。

Skill 命中只表示知识适用性，不证明 SDK 兼容性或设备执行。历史 FP16/AR32、SoC 或模型 shape 不成为框架默认值。经验仅写成 `experience.json` 草稿，须经人工或独立评审才可沉淀为 Skill。

## 验收、证据与边界

- 默认必需门槛是数值、状态、实际加速器覆盖、延迟和内存五项。项目可用 `acceptance.public` 声明自己的数值指标、阈值和失败类别，并在 `task.json.adapters` 注册其他后端。
- 性能门槛可声明为成对门槛，按同一作业内候选相对基线的比值判定，余量小于测量噪声不算通过；公开门槛的容差可从参考实现自身的误差校准。
- `oak-forge infra digest` 输出每个候选每一轮的公开结果和死路清单，供提出下一个假设时使用。
- `oak-forge infra resume` 给换了会话或被压缩过的 Agent 一份大小有上限的接手简报，含当前状态和由状态推出的下一步；`oak-forge infra note` 把决定、假定和疑问写成记录，由框架原样送回。
- 相互依赖的任务：`interfaces` 把对方定下的边界逐条变成门槛；`upstream` 钉住另一个 Campaign 的交付物，对方更新后两边的状态都会指出；`predecessor` 把旧 Campaign 学到的带进新的。
- 声明 `discipline` 后，框架检查工具脚本和候选改动里吞掉异常、忽略退出码的写法，要求兜底路径逐条声明，可用反向测试确认工具会拒绝坏输入，并要求假设和变更报告里的自造术语有定义。检查范围和看不到的情况见 [领域合同](docs/infra-contract.md) 的“编码纪律”。
- 阶段进程只继承白名单内的环境变量，SDK 路径等需在 `env_passthrough` 中声明。
- 测量必须绑定冻结协议 SHA 和 `target_device` / `cpu_protocol_fixture` 范围。真实测量还要附工作区内原始证据文件及 SHA，并进入阶段回执。
- 验收器必须检查实际候选和放置/输出，不能只根据进程退出码填写布尔值。框架校验合同与证据身份，不独立证明测量诚实。
- 独立 evaluator 是独立阶段/命令。需要对抗性保密时，项目另行配置独立账户、设备或服务；同一 OS 用户的目录不构成安全隔离。
- Candidate outcome 进入内容寻址归档；原始日志、制品和独立评测回执保留于工作区。需整体迁移时连同工作区与已冻结输入保留，绝对路径不能随意移动。
- `accepted_candidate` 默认是本次遇到的首个满足固定约束的候选；配置 `task.json.objective` 后是已通过终验的候选里公开性能测量最优的一个。两者都不代表已穷举全局最优。优化质量取决于实际编程 Worker、Skill 和测量系统。

## 文档与开发

[架构设计说明](docs/design-overview.md) · [同事快速上手](docs/quickstart.md) · [接手 Agent](docs/agent-guide.md) · [Worker SDK](docs/worker-guide.md) · [领域合同](docs/infra-contract.md) · [配置与状态参考](docs/configuration.md) · [运行时架构](docs/architecture.md) · [故障恢复](docs/recovery.md) · [运行手册](docs/runbook.md) · [实验溯源](docs/experiments.md) · [v0.3.0 版本说明](docs/release-notes-v0.3.0.md) · [v0.3.0 之后的升级说明](docs/upgrade-notes.md)

```bash
python -m unittest discover -s tests -p 'test_*.py' -v
python tests/runtime_fault_suite.py --work-root /path/to/fresh-faults
python scripts/verify_onboarding.py
python scripts/release_check.py
python -m build
```

v0.2 的通用五角色 CPU 样例保留为 `oak-forge init PATH --template cpu-fixture`；原有底层 `plan/run/context/jobs` 接口继续可用。`init` 默认语义已改为领域项目。发布包为内部工程预览，使用与分发范围见 [LICENSE](LICENSE) 和 [NOTICE](NOTICE.md)。
