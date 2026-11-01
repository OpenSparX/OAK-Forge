# OAK-Forge

**面向工程优化任务的 Agent 框架：让探索、执行、测量、审查和交付成为可恢复的工作流。**

OAK-Forge 将本项目表现最好的 Agent 工程流程产品化：灵活的编程 Worker、本地 Skill 知识、持久任务运行时，以及独立验收。可接入推理加速、算子优化、编译部署和一般软件工程任务。具体模型、SDK、算子实现和设备资产由项目接入。

**版本：0.2.0，工程预览。产品分支：`codex/agent-framework-product`。** 本分支只交付框架、通用 Skill、示例和文档。历史实验为设计提供依据；框架没有跨模型的 SOTA 排名证据，任务效果由配置的独立评测决定。

## 1. 交付能力

| 能力 | 实现 | 使用入口 |
|---|---|---|
| 工程 Agent 接入 | 注册的前台命令 Worker、JSON 交接文件、Python SDK | `context`、`oak_forge.worker` |
| 多角色协作 | Planner → Engineer → Reviewer → Evaluator → Archiver，可自定义 DAG | `init`、`plan` |
| Skill 知识 | 显式本地目录发现、内容哈希、漂移检测 | `skills` |
| 持久执行 | 独立 supervisor、进程身份、事件/消息、重复提交去重 | `run --detach`、`jobs` |
| 资源调度 | 同一执行主机上的协作式资源锁 | manifest `resources` |
| 可选模型 Router | 有界快照，从满足依赖的阶段中选择下一步 | `run --model` |
| 独立验收 | 冻结阈值、独立评测阶段、缺失/非有限测量拒收 | stage `acceptance` |
| 工具证据与恢复 | stdout/stderr/returncode 落盘，成功显式复用，不确定结果停止重放 | SDK `command` |
| 制品交付 | SHA256 内容存储、独立 producer lineage | `archive`、`ArtifactStore` |

Worker 可以是普通程序，也可以是你配置的编程 Agent。角色名称不代表自动创建了多个 LLM。内置示例用确定性 CPU 程序展示协议，真实 Agent 的选择和凭据由接入者配置。

```mermaid
flowchart LR
  User[用户 / 工程负责人] --> Control[控制面 / 冻结计划]
  Router[可选模型 Router] --> Control
  Control --> Runtime[持久任务 / 资源租约]
  Skills[本地 Skill 快照] --> Worker[工程 / 审查 Worker]
  Runtime --> Worker
  Control --> Inbox[上下文 / 取消消息]
  Inbox --> Worker
  Worker --> Evidence[工具回执 / 候选制品]
  Evidence --> Evaluator[独立 Evaluator]
  Evaluator --> Result[接受 / 拒收 / 归档]
  Worker --> Events[持久事件]
  Events --> Control
```

## 2. 环境与安装

- Python **3.10+**，运行时无第三方 Python 依赖。
- **Linux** 执行器使用 `/proc`、`flock`、PID 身份与 pidfd。macOS 可初始化项目、冻结计划、导出交接文件和比较测量；执行请放在 Linux。
- workspace 与资源锁由同一固定主机管理。NAS 可存放 workspace，但不是多主机分布式数据库。
- CPU 示例不需要 GPU、设备、SDK、模型或 API Key。

在 Linux 上获取本分支：

```bash
git clone --branch codex/agent-framework-product --single-branch \
  git@github.com:OpenSparX/OAK-Forge.git
cd OAK-Forge
python3 -m venv .venv
.venv/bin/python -m pip install .
export PATH="$PWD/.venv/bin:$PATH"
oak-forge --version
oak-forge doctor
```

预期版本为 `0.2.0`，Linux 上 `doctor` 返回 `execution_ready: true`。它只检查本地 API 前提，不连接设备或模型服务。若系统缺少 `venv/ensurepip`，使用团队已经配置好的 Python 虚拟环境安装即可。

也可从 [Releases](https://github.com/OpenSparX/OAK-Forge/releases) 下载 `oak_forge-0.2.0-py3-none-any.whl`，在自己的虚拟环境中执行 `python -m pip install /path/to/the-wheel.whl`。wheel 自带项目模板和三个通用 Skill。

## 3. 第一次完整运行

以下命令始终在**同一台 Linux 执行主机**执行，使用全新的目录：

```bash
export FORGE_PROJECT=/tmp/forge-team
export FORGE_WORKSPACE=/tmp/forge-team-run-001
oak-forge init "$FORGE_PROJECT"
oak-forge plan "$FORGE_PROJECT/workflow.json" --workspace "$FORGE_WORKSPACE"
oak-forge context --workspace "$FORGE_WORKSPACE" --stage engineer \
  --output "$FORGE_PROJECT/engineer-handoff.json"
oak-forge run --workspace "$FORGE_WORKSPACE"
oak-forge status --workspace "$FORGE_WORKSPACE"
```

`init` 和 `plan` 不覆盖已有项目或冻结计划。预期最终结果包含：

```json
{"status":"completed","accepted":true,"stages":{
  "plan":"passed","engineer":"passed","review":"passed",
  "evaluate":"passed","archive":"passed"
}}
```

示例计算一组整数的平方和：工程 Worker 生成候选，Reviewer 检查结构和样例覆盖，独立 Evaluator 使用另一种实现计算参考答案，最后归档。它验证协作协议，**不执行真实模型推理，也不调用 LLM**。

再次执行同一个 `run` 会校验已有回执，不重放成功任务。要验证拒收，在另一个新项目中将 `settings.json` 的 `method` 改为 `broken`，然后再 `plan/run`：Evaluator 拒收，`archive` 保持 `pending`，命令退出码为 1。具体操作见 [上手教程](docs/quickstart.md)。

## 4. 项目与运行目录

```text
project/
├── workflow.json       # 角色、依赖、命令、资源、验收门槛
├── settings.json       # 示例候选策略，真实任务可换成自己的配置
├── worker.py           # 五角色的确定性示例，可替换工程 Worker
├── AGENT_TASK.md       # 编程 Agent 的输入输出任务说明
└── skills/             # 随包 Skill 快照，可接入自己的 Skill 库

workspace/
├── workflow.json       # 展开路径后冻结的计划
├── freeze.json         # 计划 SHA256
├── coordinator.json    # coordinator 状态与进程身份
├── result.json         # running/paused/completed/needs_review
├── receipts/           # 阶段输出、哈希、验收结果
├── decisions/          # 可选模型 Router 的占额与决策
├── runtime/
│   ├── state.sqlite    # 任务、事件、消息、版本和制品登记
│   └── jobs/JOB_ID/
│       ├── output.log
│       ├── runner.log
│       └── commands/   # SDK 细分命令的请求、日志与回执
└── cas/                # 示例归档的内容与独立执行 lineage
```

`result.json`、`workflow.json`、`freeze.json`、coordinator 文件及 `runtime/receipts/decisions` 是框架状态，不能声明为 Worker 输出目标。

## 5. 接入自己的编程 Agent

1. 明确目标、允许读取的文件、候选输出格式与独立验收合同。
2. 编写一个**前台运行**的 adapter，调用你已经配置好的编程 Agent，等待完成并写出声明的输出。
3. 替换 `engineer.argv`；把 adapter、任务文件和需要固定的源码加入 `inputs`，把依赖加入 `needs`。
4. 调整完项目再冻结到新 workspace。已冻结的源码、Skill 和阈值不能原地修改。
5. 让 Reviewer/Evaluator 检查候选。修复进入新 workspace，保留旧拒收结果。

Worker SDK 的最小接口：

```python
from oak_forge.worker import WorkerContext

ctx = WorkerContext.from_environment()
ctx.observe({"phase": "engineering_started"})
# 替换为项目实际支持的 CLI。工具必须前台运行。
receipt = ctx.command("compile", ["/absolute/path/to/tool", "--config", "project.json"])
ctx.output("build_receipt", {"command_receipt": receipt["receipt_path"]})
```

输出 ID 和格式由项目定义，示例字典不会自动成为合格候选。`ctx.command` 先保存命令请求、两个日志流、退出码和哈希，再传播失败。重用成功回执要显式设 `reuse_success=True`；失败或结果不确定的命令不会自动重跑。候选文件仍需独立声明和核验。

[Worker 指南](docs/worker-guide.md) 提供完整协议、租约继承与消息处理；[Agent 接手指南](docs/agent-guide.md) 可直接交给另一个 Agent；[命令 Worker 示例](examples/command_worker.py) 展示现有 CLI 包装方法。框架不绑定具体编程 Agent 厂商。

## 6. 后台运行与接管

```bash
oak-forge run --workspace "$FORGE_WORKSPACE" --detach
oak-forge status --workspace "$FORGE_WORKSPACE"
oak-forge jobs --root "$FORGE_WORKSPACE/runtime" status
oak-forge jobs --root "$FORGE_WORKSPACE/runtime" events
```

`--detach` 启动独立 coordinator；它和 job supervisor 不依附当前聊天或终端。启动回执只表示进程已启动，最终以状态和验收回执为准。coordinator 退出后，已提交任务继续；再次在固定主机执行同一 `run`，校验并恢复调度。

`--timeout` 限制 coordinator 本次循环，到时记录 `paused`，不取消已有任务；stage 的 `timeout_s` 限制实际 job 执行。两者不是累计研究时间/费用预算。主机重启后的服务拉起由自己的进程管理器配置。

## 7. 运行中观察、消息与取消

用 `jobs status` 找到实际 `JOB_ID` 后执行：

```bash
oak-forge jobs --root "$FORGE_WORKSPACE/runtime" tail JOB_ID
oak-forge jobs --root "$FORGE_WORKSPACE/runtime" steer JOB_ID \
  --message-id context-001 --payload '{"note":"请在下一个安全边界检查当前进展"}'
oak-forge jobs --root "$FORGE_WORKSPACE/runtime" cancel JOB_ID \
  --message-id cancel-001 --reason "本次候选停止"
```

状态和消息不必等 Worker 的一次编译/推理结束。`steer` 是持久消息，Worker 显式读取并确认；不会自动修改 argv、代码或阈值。消息 ID 去重，不同内容复用 ID 会拒绝。host cancel 仅处理确认归属的进程组，远端设备任务需要自己的生命周期协议。

## 8. Skill、资源和独立验收

```bash
oak-forge skills
oak-forge skills /path/to/team/skill-library
```

在 `skill_roots` 填入实际目录。冻结时记录路径和完整内容哈希，恢复时检查漂移。框架不自动执行 Skill 脚本，也不将其内容当作新授权。

多个任务争用同一设备、GPU 或传输链路时，引用同一组绝对资源锁路径。独立阶段通过 `max_parallel` 并行，所需资源仍互斥；仅同一固定主机上的合作进程受此机制约束。

验收门槛属于独立 Evaluator，例如：

```json
{"gates": {
  "correctness": {"min": 0.99},
  "state_exact": {"equals": true},
  "latency_ms": {"max": 100.0}
}}
```

真实评测工具需要产生同名测量。退出码 0、文件存在和 Worker 自报完成不能代替验收。冻结前检查无效阈值；缺字段、NaN/Inf 或不达标会拒收。角色标签划分职责；对抗性隔离需独立 UID、容器或主机。

## 9. 可选云端 Router

默认调度无需 API。需要模型选择下一阶段时：

```bash
read -rs OAK_FORGE_API_KEY
export OAK_FORGE_API_KEY
oak-forge run --workspace "$FORGE_WORKSPACE" --model YOUR_AVAILABLE_MODEL --detach
unset OAK_FORGE_API_KEY
```

默认地址 `https://api.deepseek.com`，可用 `--base-url` 指定其他 HTTPS Chat Completions 兼容服务；模型名应与账号可用列表一致。Key 不保存到计划或决策回执，也不继承给 Worker。编程 Agent 的其他凭据通过它自己的受控配置提供。

每次只发送有界 ready 阶段摘要与状态，不发送源码、日志、Skill 正文或模型文件。调用前持久占额，默认最多 20 次；没有新 ready 阶段时不重复调用。Router 只能选择宿主允许的阶段，不能修改命令、依赖或验收。真实的自主编程能力由接入的工程 Worker 提供。

## 10. 测试、打包与交付

```bash
python -m unittest discover -s tests -p 'test_*.py' -v
python tests/runtime_fault_suite.py --work-root /tmp/forge-faults
python scripts/verify_onboarding.py
python scripts/release_check.py
python -m pip install build
python -m build
```

进程与恢复检查需要 Linux，使用 CPU 子进程与合成资源锁，不访问 GPU、ADB 或模型服务。CI 在 Python 3.10/3.12/3.13 上测试，并验证从安装包完成初始化、验收、拒收和恢复。wheel 与源码包通过 GitHub Release 交付。

## 11. 文档地图与边界

| 场景 | 文档 |
|---|---|
| 第一次运行、验证成功与失败 | [上手教程](docs/quickstart.md) |
| 另一个 Agent 接手任务 | [Agent 接手指南](docs/agent-guide.md) |
| 实现 Worker / 接编程 Agent | [Worker 协议与 SDK](docs/worker-guide.md) |
| 编写 manifest 与门槛 | [工作流合同](docs/workflow.md) |
| 部署、日志、错误分类与恢复 | [运行手册](docs/runbook.md)、[恢复语义](docs/recovery.md) |
| 理解控制面、执行面和消息 | [架构](docs/architecture.md) |
| 接设备与工具链 | [设备接入](docs/npu-adapter.md) |
| 历史经验和证据范围 | [实验依据](docs/experiments.md)、[版本记录](CHANGELOG.md) |

当前是固定 Linux 主机上的协作式框架。SQLite DELETE/FULL 和 fsync 的持久性取决于文件系统；没有分布式 exactly-once、恶意同 UID 隔离、远端 NPU 抢占/接管或脱离编程 Worker 的自主研发保证。模型与 SDK 不属于此产品分支。组织使用许可见 [LICENSE](LICENSE)。
