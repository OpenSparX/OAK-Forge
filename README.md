# OAK-Forge

**把模型与算子优化，从一次聊天里的尝试，变成可恢复、可验证的工程任务。**

OAK-Forge 是面向 NPU 推理加速与算子工程的 Agent 工作流框架。它将灵活的工程 Worker、可校验的 Skill 知识和持久执行底座结合起来。名字中的 Forge 指反复编译、测量和验证的工程过程。

**版本：0.1.0，工程预览。** Python 3.10+；执行器支持 Linux；运行时无第三方 Python 依赖。macOS 可做计划、Skill 检索和验收比较，执行任务请放到 Linux 主机。

## 五分钟运行

在 Linux 上：

```bash
git clone git@github.com:OpenSparX/OAK-Forge.git
cd OAK-Forge
python3 -m venv .venv
.venv/bin/python -m pip install .
.venv/bin/oak-forge demo --workspace /tmp/oak-forge-demo
.venv/bin/oak-forge status --workspace /tmp/oak-forge-demo
```

预期得到 `status: completed`、`accepted: true`。这个示例只做 **CPU 合成计算**，验证准备、Worker、独立评分与制品归档链路；没有使用模型、GPU 或 NPU，也不代表真实模型达标。

长任务可脱离终端：

```bash
.venv/bin/oak-forge demo --workspace /tmp/oak-forge-background --detach
.venv/bin/oak-forge status --workspace /tmp/oak-forge-background
```

启动回执不等于任务完成。每个任务由独立 supervisor 执行；重新运行同一 workspace 会核对已有回执，不重放已完成的任务。主机重启后的自动启动需自行配置服务管理器。

## 三种方案的合成

| 来源 | 保留的能力 | 在产品中的实现 |
|---|---|---|
| A：灵活工程 Agent | 探索路径、写代码、定位未知问题 | 注册命令 Worker；可接外部编程 Agent，产物进入新一轮候选 |
| B：框架与 Skill | 平台知识、输入输出合同、阶段依赖 | Skill 内容哈希、冻结 DAG、输入文件校验、显式输出 |
| C/C2：持久化与独立验证 | 控制与执行解耦、资源互斥、失败恢复、证据留存 | Linux supervisor、事件/消息队列、版本隔离、验收回执、内容寻址归档 |

角色是可配置的职责，不能根据角色数量推断有多少独立 LLM。Worker 可以是普通程序，也可以是已经配置好的工程 Agent 进程。

```mermaid
flowchart LR
  User[用户 / 工程负责人] --> Control[主控 / 可选模型 Router]
  Skills[本地 Skill 库与内容哈希] --> Control
  Control --> Host[冻结 DAG / 依赖与合同检查]
  Host --> Runtime[持久任务 / 事件 / 消息 / 资源租约]
  Runtime --> Engineer[工程 Worker]
  Runtime --> Compiler[编译 Worker]
  Runtime --> Device[设备 Worker]
  Device --> NPU[配置的 NPU]
  Engineer --> Artifacts[候选与制品]
  Compiler --> Artifacts
  NPU --> Evidence[测量与原始证据]
  Artifacts --> Eval[独立评测阶段]
  Evidence --> Eval
  Eval --> Decision[接受 / 拒收的冻结结果]
```

## 接入真实 NPU 任务

1. 按 [接入指南](docs/npu-adapter.md) 配置 Linux 主机、设备、SDK、模型与工具。
2. 从 [NPU 工作流模板](examples/npu-workflow.template.json) 创建自己的 manifest。模板必须填完并移除 `template: true` 才能冻结。
3. 明确输入文件、工具代码、Skill、输出、资源与独立验收门槛。
4. 冻结并执行：

```bash
oak-forge skills /path/to/your/skill-library
oak-forge plan /path/to/configured-workflow.json --workspace /data/forge/run-001
oak-forge context --workspace /data/forge/run-001 --stage export
oak-forge run --workspace /data/forge/run-001 --detach
oak-forge status --workspace /data/forge/run-001
```

只读取显式指定的 Skill 根目录，不自动安装或执行其中代码。随包提供三个可迁移 Skill：[NPU 推理](skills/npu-inference/SKILL.md)、[数值验证](skills/numerical-validation/SKILL.md)、[实验恢复](skills/experiment-recovery/SKILL.md)。自有模型与平台的私有 Skill 库通过本地路径接入，无需提交仓库。

不传目录的 `oak-forge skills` 列出随安装包提供的三个 Skill。

## 可选云端 Router

默认按冻结 DAG 调度，无需 API。启用模型时使用显式模型名和环境变量：

```bash
read -rs OAK_FORGE_API_KEY
export OAK_FORGE_API_KEY
oak-forge run --workspace /data/forge/run-001 --model YOUR_AVAILABLE_MODEL --detach
unset OAK_FORGE_API_KEY
```

默认 API base 为 `https://api.deepseek.com`，也支持显式 `--base-url` 的 HTTPS Chat Completions 兼容服务。模型名需与账号可用列表一致。本次打包没有使用历史 API Key，也没有真实 API 调用。

Router 每次只接收有界的待运行阶段描述与状态，选择已注册且依赖满足的阶段。它不能修改 argv、验收门槛、资源或任意写代码；不会把日志、模型、源码或 Skill 正文自动发送到云端。阶段描述仍会发送给配置的服务商。调用预算默认 20 次，调用前先落盘占额；状态不变、任务仍在运行时不反复调用模型。

## 验收与实验依据

首次验收固定后，保留每一轮的真实结果。普通进程退出成功并不意味着模型合格。`accept` 只比较测量与合同，不证明测量真实；真实 NPU placement、完整 logits、状态、时延和归档必须由配置的评测工具产生。

历史 Gemma3 1B / V81 实验：A 初轮失败；B 初轮失败；额外 FP16 恢复轮通过；C 原轮状态检查失败；C2 修复后通过。C2 的 native warm 128→32 测试中位 TTFT 约 0.200 秒、decode 23.76 token/s，数值 top1 一致 1015/1024。

这些是**历史候选**的结果。C2 继承前序经验，量化/精度、运行时和执行策略也有变化，不能证明框架的单变量因果优势；本产品的新打包版本没有重新做模型上板验收。详见 [实验记录](docs/experiments.md) 和 [精简证据](evidence/experiment-summary.json)。

## 测试与开发

```bash
python -m unittest discover -s tests -p 'test_*.py' -v
python tests/runtime_fault_suite.py --work-root /tmp/forge-faults
python scripts/release_check.py
```

第二条需要 Linux，使用真实 CPU 进程与合成资源锁测试重复提交、主控被杀、版本隔离、取消身份保护、事务崩溃、锁继承、排队与孤儿任务。它不操作 GPU/ADB。GitHub Actions 配置在 Linux Python 3.10/3.12/3.13 上运行，发布时的实测记录见 `evidence/release-validation.json`。

## 当前边界

- 单个固定 Linux 主机，协作式资源锁；SQLite DELETE/FULL 与 fsync 的实际持久性取决于文件系统。没有分布式 exactly-once 或恶意同 UID 隔离保证。
- 已提交任务和独立 coordinator 可继续运行；没有承诺关闭编程 Agent 后自动研究并编写新源码。
- board 资源锁保护合作进程；不等于远端 NPU 抢占、取消或接管协议。
- 历史模型验证上下文上限 1024；每次 RPC reset。持续聊天、生成后追加与更长上下文需另验。
- 不包含模型权重、Gemma tokenizer、QAIRT/Hexagon SDK、ADB、NDK 或平台专有二进制。参考 native 源码位于 [references/gemma3-v81](references/gemma3-v81/README.md)。

更多说明：[架构](docs/architecture.md) · [工作流合同](docs/workflow.md) · [设备接入](docs/npu-adapter.md) · [恢复语义](docs/recovery.md) · [版本记录](CHANGELOG.md)。仓库采用组织内部使用许可，见 [LICENSE](LICENSE)。
