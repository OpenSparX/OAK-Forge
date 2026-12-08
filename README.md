# OAK-Forge

**面向 AI 基础设施优化（推理加速、算子开发与编译部署）的轻量、冻结合同 Agent 裁决与执行框架。**

> 📄 **论文链接（arXiv）**：[arXiv:2612.09760](https://arxiv.org/abs/2612.09760) · **技术报告仓库**：[OAK-Forge Technical Report](https://github.com/OpenSparX/OAK-Forge-Technical-Report)

OAK-Forge 将**观测执行**与**裁决判定**彻底解耦：外层工程师或编程 Agent 提出优化假设，项目 Worker 执行构建、部署与原始测量，框架基于冻结的验收合同、同作业交错配对统计、受预算约束的独立留出终验以及运行时完整性检查做出可复现裁决。所有状态、候选记录、回执与原始样本对持久化在文件系统中，无第三方 Python 运行时依赖，支持断点续跑与只读离线反事实回放。

当前版本为 **v0.7.0**（整合技术报告对应 `v0.5.0` / `v0.5.1rc1` 全部裁决与审计模块），由 `main` 提供。Git 标签、Python 包与 CLI 使用统一版本号。[变更记录](CHANGELOG.md) · [全部标签](https://github.com/OpenSparX/OAK-Forge/tags)

| 版本 | 主要变化 |
|---|---|
| [v0.7.0](docs/release-notes-v0.7.0.md) | 同作业交错配对晋级、单侧 McNemar / Nam-Tango 非劣效门、`oak_forge.timing` 防篡改计时、`oak_forge.probes`、`infra replay` 离线回放与预算记账 |
| [v0.6.0](docs/release-notes-v0.6.0.md) | 早期工程预览版：配对验收基础、源码检查、续跑简报与跨任务接口 |
| [v0.5.0](docs/release-notes-v0.5.0.md) | 阶段级恢复、共享准备、候选内重试与公开门槛 |
| [v0.4.0](docs/release-notes-v0.4.0.md) | 目标版本、精简交接与状态变化唤醒 |

## 适用任务

| 任务 | 典型工作 | 验收关注点 |
|---|---|---|
| 推理加速 | 低比特量化（PTQ/QAT）、图优化、KV 状态处理、后端放置 | 配对非劣效精度、状态一致性、加速器执行证据、延迟与内存 |
| 算子开发 | CUDA / Triton / NPU 算子实现、融合、分块、布局与访存 | 边界 shape/layout 正确性、参考零回退、同作业配对延迟收益 |
| 编译与部署 | 编译参数、上下文生成、运行时接入与异构部署 | 构建产物哈希身份、目标设备加载、上游产物绑定与端到端性能 |

新项目默认生成 Qualcomm QAIRT / HTP V81 模板，实际 SoC、SDK、工具链、参考资产与测量协议由项目提供；其他平台可声明自定义适配器。[接入 V81](docs/npu-adapter.md) · [领域合同](docs/infra-contract.md)

## 一轮优化如何运行

~~~mermaid
flowchart TD
    P["工程师或外层 Agent 注册优化假设"] --> C["Campaign 冻结目标、工具与验收规则"]
    C --> S["共享准备<br/>平台核验、参考、基线分析"]
    S --> W["候选 Workflow<br/>实现、编译、部署"]
    W --> G{"公开质量与性能门槛<br/>(同作业配对 / 源码检查 / 运行时探针)"}
    G -->|"公开反馈与剩余预算"| W
    G -->|"达标且晋级"| E{"独立终验<br/>(隔离留出集 + 读预算)"}
    E -->|"通过"| A["交付候选与哈希回执"]
    E -->|"有效拒绝"| F["关闭自动调优并保留证据"]
~~~

Campaign 管理预算、候选谱系与四类故障分类；Workflow 调度冻结 DAG 并发布带 SHA-256 的阶段回执；Linux Runtime Kernel 负责独立会话监督、独占设备租约与 SQLite 作业状态。[架构设计](docs/design-overview.md) · [运行时架构](docs/architecture.md)

- **N（噪声与跨作业偏移）：同作业交错配对与单侧统计门。** `acceptance.paired` 支持单侧 Student-$t$ 比值上界（`ratio_bound`）、精确单侧 McNemar 优效检验（`discordant_sign`）以及零假设约束 MLE 配对非劣效得分检验反演（Nam/Tango `non_inferiority`）。同作业交错配对晋级（`paired_with_incumbent`）消除跨作业硬件漂移；跨作业场景自动回退至两样本 Welch $t$-界。
- **A（有限样本方差与自适应过拟合）：隔离留出终验与读预算。** 候选仅在通过全部公开门槛后进入独立终验，单一 `final_verdict` 在全新作业中校验模式、平台、哈希绑定和冻结门槛，并扣减项目级留出读预算（`holdout_ledger`）。
- **T（进程内篡改与静默回退）：运行时计时加固与探针。** `oak_forge.timing` 在导入候选前捕获计时原语与 `torch`/`torch.Tensor`（全继承链）命名空间，结合轮换原地重填缓冲、输出校验、设备/墙钟比对与逐流 Triton 启动计数降低进程内篡改面；`oak_forge.probes` 统计参考调用与内核启动次数；源码检查与负例测试拦截静默回退。建议对最终评估进一步启用独立只读 OS 身份隔离。
- **离线反事实回放与回执核验。** `oak-forge infra replay`（`oak_forge.verdicts`）可在不改动历史工作区的前提下 100% 复现历史裁决，并用 9 种内置规则或自定义插件离线对比裁决错误率；`oak_forge.records` 在排行榜与晋级读取前重算原始样本对并核验阶段回执及测量预算（`budget`）。
- **长程恢复与跨任务衔接。** `infra resume` 生成定长续跑简报（默认上限 6,000 字符），`infra digest` 与 `infra note` 保留可审计轨迹；`interfaces`、`upstream`（字节哈希绑定区分阻塞性漂移与非阻塞陈旧）与 `predecessor` 支持多阶段上下游衔接。

仓库内置推理、算子、性能分析、数值验证、QAIRT/V81 和实验恢复六类 Skill，按任务、平台、SDK 与阶段自动路由。[Skill 与任务配置](docs/configuration.md)

## 五分钟上手

运行端需要 Linux、Python 3.10+、`/proc` 和可靠 POSIX 文件锁，无第三方 Python 运行时依赖。macOS 支持安装、规划、历史查看与只读回放。

~~~bash
git clone --branch main git@github.com:OpenSparX/OAK-Forge.git
cd OAK-Forge
python3 -m venv .venv
. .venv/bin/activate
python -m pip install .
oak-forge doctor
~~~

在 Linux 运行 CPU 协议样例（使用合成数据，无需模型、GPU、ADB 或模型 API）：

~~~bash
oak-forge init ./demo --fixture
oak-forge infra plan --project ./demo
oak-forge infra start --project ./demo --campaign ./run
oak-forge infra run --campaign ./run
oak-forge infra status --campaign ./run
oak-forge infra resume --campaign ./run
~~~

预期 `baseline` 未过公开数值门槛，`repair-numerics` 通过；工作区保留全部阶段回执与原始样本对，可用 `oak-forge infra replay --campaign ./run` 进行只读反事实规则回放。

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

配置通过后，使用 `infra start` 冻结任务，使用 `infra run --detach` 启动后台协调器，或通过 `infra submit --run` 提交外部产物经冻结门槛检验。若需让开发 Worker 无法访问留出数据，请以独立账户、容器或只读评估服务运行终验。[配置与状态](docs/configuration.md) · [Worker 接入](docs/worker-guide.md) · [接手与恢复](docs/agent-guide.md)

## 技术报告中的实证验证

以下核心实证结果来自 2026 年 12 月修订版 [arXiv:2612.09760](https://arxiv.org/abs/2612.09760)（[OAK-Forge Technical Report](https://github.com/OpenSparX/OAK-Forge-Technical-Report)，*OAK-Forge: Measuring and Mitigating Verdict Errors in AI-Infrastructure Agents*）：

| 实验 | 覆盖范围 | 关键实测结论 |
|---|---|---|
| **E1：H20 算子裁决基准（隔离 N）** | 110 个 Triton 实例 × 5 负载 × 10 轮；含同场 ForgeKernel ABBA 镜像对照与聚类敏感性 | 跨作业对比即使空闲 GPU 仍有 ~4% 偏移，负载下误晋级 11–14%（切换负载 26–28%）；同作业交错配对降至 **2.1%**（剔除 CI 跨 3% 边界样本后 **0.0%**，负载零拷贝 **0/960**），同 56 ms 预算下显著优于 ABBA 镜像点估计（3.75% vs 1.88%，$p=0.0001$） |
| **E2：量化决策回放与重采样（隔离 A）** | 208 次真实量化运行、644 条决策回放、3,187 产物三互斥集评估 + 600 产物多深度重采样 | `infra replay` 100% 复现保真度；独立第三测试集上，选择集点估计夸大精度 +0.50 pp 且误接受 **9/161**，单独留出集点估计（5/161）或选择集下界（4/161）仍不足，两者结合（OAK-Forge）将偏差降至 +0.03 pp 且误接受 **0/161**（有效接受率 95.9%） |
| **E3：四轮对抗篡改与隐藏输入（隔离 T）** | 4 轮红蓝对抗（T1/T2/T5'/T8 及预注册新底座 T9–T11）+ 20 个未见形状/布局违规（C1/C2） | 仅哈希冻结终验器仍接受 **20/20** 改表/缓存样本；`oak_forge.timing` 在预注册新底座上拦截 **10/10 T9** 与 **10/10 T10**（0 误报），隐藏终验捕获 **20/20 C1/C2**，T11 实证非 Triton 私有流盲区（明确进程外隔离边界） |
| **在线 Agent 研究与单元测试** | 6 项短期单阶段研究共 312 次 Claude Sonnet 运行 + 346 项单元测试 | 消除早期流程摩擦后，短期单阶段任务未观察到交付质量下降；单靠在线运行难以检出稀有裁决错误，需结合 E1–E3 离线审计 |

## 开发与文档

[快速上手](docs/quickstart.md) · [运行手册](docs/runbook.md) · [故障恢复](docs/recovery.md) · [升级说明](docs/upgrade-notes.md) · [变更记录](CHANGELOG.md) · [LICENSE](LICENSE) · [NOTICE](NOTICE.md)

~~~bash
python -m unittest discover -s tests -p 'test_*.py' -v
python tests/runtime_fault_suite.py --work-root /path/to/fresh-faults
python scripts/verify_onboarding.py
python scripts/release_check.py
~~~
