# OAK-Forge

**面向长时运行的推理加速、算子开发和编译部署的轻量 Agent 框架。**

> 📄 **技术报告链接**：[OAK-Forge Technical Report](https://github.com/OpenSparX/OAK-Forge-Technical-Report)

OAK-Forge 用冻结的验收合同组织一轮推理优化。工程师或编程 Agent 提出假设，项目提供的 Worker 执行实现、编译、部署和测量，框架根据观测数据和固定规则作出判定。执行状态、候选结果和尝试回执保存在工作区，设备或会话中断后可以从同一份记录继续。

当前版本为 **v0.6.0**，由 `main` 提供。Git 标签、Python 包和 CLI 使用同一版本号。 [变更记录](CHANGELOG.md) · [全部标签](https://github.com/OpenSparX/OAK-Forge/tags)

| 版本 | 主要变化 |
|---|---|
| [v0.6.0](docs/release-notes-v0.6.0.md) | 配对验收、测量过程检查、续跑简报与跨任务接口 |
| [v0.5.0](docs/release-notes-v0.5.0.md) | 阶段级恢复、共享准备、候选内重试与公开门槛 |
| [v0.4.0](docs/release-notes-v0.4.0.md) | 目标版本、精简交接与状态变化唤醒 |

## 适用任务

| 任务 | 典型工作 | 验收关注点 |
|---|---|---|
| 推理加速 | 量化、图优化、KV 状态处理、后端放置 | 任务质量、状态一致性、加速器执行证据、延迟与内存 |
| 算子开发 | 算子实现、融合、分块、布局与访存 | 边界 shape、数值误差、算子性能及图级收益 |
| 编译与部署 | 编译参数、上下文生成、运行时接入 | 构建产物身份、目标设备加载、正确性与性能 |

新项目默认生成 Qualcomm QAIRT / HTP V81 模板。实际 SoC、SDK、工具链、参考资产和测量协议由项目提供。其他平台可声明自己的适配器。 [接入 V81](docs/npu-adapter.md) · [领域合同](docs/infra-contract.md)

## 一轮优化如何运行

~~~mermaid
flowchart TD
    P["工程师或外层 Agent 注册优化假设"] --> C["Campaign 冻结目标、工具与验收规则"]
    C --> S["共享准备<br/>平台核验、参考、基线分析"]
    S --> W["候选 Workflow<br/>实现、编译、部署"]
    W --> G{"公开质量与性能门槛"}
    G -->|"公开反馈与剩余预算"| W
    G -->|"达标"| E{"独立终验"}
    E -->|"通过"| A["交付候选与验收回执"]
    E -->|"有效拒绝"| F["关闭自动调优并保留证据"]
~~~

Campaign 管理预算和候选选择。Workflow 根据阶段依赖调度，发布带哈希的输出回执。Linux Kernel 为作业提供独立监督、资源租约和持久状态。外层 Agent 可在运行中补充提案。可选的模型 Router 只在可运行的已注册假设中选择。 [架构设计](docs/design-overview.md) · [运行时架构](docs/architecture.md)

- **验收按冻结规则执行。** 公开测量可以驱动候选重试。配对门槛可从同一作业内的基线与候选样本计算性能比值，或对配对二元结果执行双侧精确检验。公开门槛也可根据参考实现的自身波动校准容差。配置优化目标时，候选须先通过终验。使用配对性能指标择优时，候选的公开收益须超过双方的噪声范围，才可替换已有交付。
- **检查测量过程。** 可为工具配置源码检查和负例测试，识别常量门槛、吞掉异常等常见问题，并验证工具会拒绝指定的错误输入。真实测量要提供原始证据文件。哈希用于核对这些文件的身份，实际执行与测量质量依赖项目的评估器和采集链路。
- **按故障类型恢复。** 公开门槛未过可以触发候选内重试或新候选。对可恢复的工具故障，排除原因后可以用 `infra retry-stage` 创建新的阶段尝试。旧作业、输出和回执保留供追查。外部结果不确定时需要先确认设备状态。
- **从文件接手任务。** `infra resume` 组装目标、状态、下一步和有待处理的笔记，默认以 6,000 字符为目标长度。用 `infra digest` 查每轮公开结果，用 `infra note` 保留原始理由与发现。外层集成可用 `infra status --since` 按状态变化唤醒 Agent。
- **用可测接口连接任务。** `interfaces` 将跨任务约束写成公开测量和终验都能检查的条件，`upstream` 绑定上游交付与回执。上游后来发布新候选时，状态提示当前结果适用于旧版本。历史 Campaign 的笔记和尝试也可通过 `predecessor` 带入新实验。

仓库内置推理、算子、性能分析、数值验证、QAIRT/V81 和实验恢复六类 Skill。框架根据任务、目标平台、SDK 和阶段的适用性匹配 Skill。 [Skill 与任务配置](docs/configuration.md)

## 五分钟上手

运行端需要 Linux、Python 3.10+、`/proc` 和可靠的 POSIX 文件锁。框架无第三方 Python 运行时依赖。macOS 可以准备项目、查看配置和读取历史。

~~~bash
git clone --branch main git@github.com:OpenSparX/OAK-Forge.git
cd OAK-Forge
python3 -m venv .venv
. .venv/bin/activate
python -m pip install .
oak-forge doctor
~~~

在 Linux 运行 CPU 协议样例。样例使用合成数据，无需模型、GPU、ADB 或模型 API。

~~~bash
oak-forge init ./demo --fixture
oak-forge infra plan --project ./demo
oak-forge infra start --project ./demo --campaign ./run
oak-forge infra run --campaign ./run
oak-forge infra status --campaign ./run
oak-forge infra resume --campaign ./run
~~~

预期 `baseline` 未过公开数值门槛，`repair-numerics` 通过。工作区保留两个候选的结果和阶段回执。

## 接入真实项目

~~~bash
oak-forge init ./target --kind inference_acceleration
oak-forge infra plan --project ./target
~~~

| 配置 | 填写内容 |
|---|---|
| `task.json` | 目标平台、工作负载与参考资产身份、测量协议、公开与终验门槛、预算 |
| `tools.json` | 各阶段前台命令、输入、输出和资源租约 |
| `hypotheses.json` | 初始假设、触发条件和预期验证内容 |
| `project.json` | Skill 来源、资源锁及显式传入的环境变量 |

配置通过后，使用 `infra start` 冻结任务，使用 `infra run --detach` 启动后台协调器。Worker 可封装现有推理工具或编程 Agent。若需要让开发 Worker 无法访问留出数据，请以独立账户、容器或评估服务运行终验。 [配置与状态](docs/configuration.md) · [Worker 接入](docs/worker-guide.md) · [接手与恢复](docs/agent-guide.md)

## 技术报告中的验证

以下结果来自 2026 年 11 月的 *OAK-Forge: A Thin, Contract-Frozen Harness for Long-Running AI-Infrastructure Optimization Agents*，§8–9。

| 验证 | 报告结果 |
|---|---|
| Linux 行为验证 | 170 项单元与端到端测试、8 项进程故障注入测试、13 项上手流程通过 |
| 真实 CPU 量化校准 | 23 个作业用时 26.9 秒，其中框架检查 1.7 秒。两块矩阵的激活加权权重误差平均下降约 1.836%。候选在设备终验前停止 |
| 测量波动模拟 | 在报告设定的独立噪声模型下，无实际改进的候选通过“不变慢”门槛的比例，从点估计的 49%–51% 降至 0%–3.7% |
| 续跑简报 | 完整上下文约 27.3 万字符时，简报为 5,878 字符，并报告省略条数 |

报告采用固定脚本作为 Worker。真实任务的结果对应 CPU 校准，硬件收益、实时 Agent 的接手成功率和 token 节省仍待实测。 [实验与历史验证](docs/experiments.md) · [既有发布验证](evidence/release-validation.json)

## 开发与文档

[快速上手](docs/quickstart.md) · [运行手册](docs/runbook.md) · [故障恢复](docs/recovery.md) · [变更记录](CHANGELOG.md) · [LICENSE](LICENSE) · [NOTICE](NOTICE.md)

~~~bash
python -m unittest discover -s tests -p 'test_*.py' -v
python tests/runtime_fault_suite.py --work-root /path/to/fresh-faults
python scripts/verify_onboarding.py
python scripts/release_check.py
~~~
