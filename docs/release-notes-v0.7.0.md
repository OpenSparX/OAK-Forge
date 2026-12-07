# OAK-Forge v0.7.0 版本说明

GitHub `v0.7.0` 正式发布技术报告对应的核心实现（整合内部开发线 `v0.5.0` / `v0.5.1rc1` 全部裁决与审计能力，取代此前 `v0.6.0` 的早期预览版），使公开主干与技术报告 [OAK-Forge Technical Report](https://github.com/OpenSparX/OAK-Forge-Technical-Report) 完全对齐。

## 核心更新

1. **同作业交错配对晋级与单侧统计门槛（N：消除跨作业硬件偏移）**
   - `acceptance.paired` 支持单侧 Student-$t$ 比值上界（`ratio_bound`）、精确单侧 McNemar 优效检验（`discordant_sign`）以及基于零假设约束 MLE 的配对非劣效得分检验反演（Nam/Tango `non_inferiority`）。
   - 同作业交错配对晋级（`paired_with_incumbent`）在同一作业内交替计时挑战者与在位者，消除跨作业偏移；跨作业模式自动回退至两样本 Welch $t$-界。

2. **独立留出终验、读预算与交付记录规范（A：抑制自适应过拟合）**
   - 独立终验阶段仅在候选通过全部公开门槛后、在全新作业中读取隔离留出数据，且由单一 `final_verdict` 裁决并扣减项目级留出读预算（`holdout_ledger`）。
   - 支持 `submit --run`、规范化交付记录声明字段、空改动（`noop`）自动拦截，以及基线变化后带陈旧标记的继任 Campaign 变基（`rebase`）。

3. **进程内配对计时加固与运行时探针（T：降低进程内篡改面）**
   - 新增 `oak_forge.timing`：导入候选前捕获计时原语（CUDA Event、synchronize、stream、`perf_counter`、`Tensor.copy_`）及 `torch`/`torch.Tensor`（全继承链）/`torch.nn.functional`/`torch.cuda` 命名空间，配合轮换原地重填缓冲、每块输出核对、设备/墙钟比对与逐流 Triton 启动计数，以 `timing_integrity_failures`（`max: 0`）计入门槛。
   - 新增 `oak_forge.probes`：统计候选执行时的参考实现调用次数（`reference_calls`）与 Triton 内核启动次数（`kernel_launches_min`）。

4. **只读离线反事实回放、回执核验与测量预算记账**
   - 新增 `oak-forge infra replay` 与 `oak_forge.verdicts`：在不修改任何历史文件的前提下，重算历史裁决（验证 100% 复现保真度）并用 9 种内置规则或自定义插件离线对比裁决结果。
   - 新增 `oak_forge.records` 与 `oak_forge.index`：排行榜、晋级和早停在读取历史记录前均先核对阶段回执并从原始样本对重算统计量；每条门槛结论记录测量预算（`budget`）。

## 升级说明

- 既有 Campaign 钉住了框架源码哈希，升级至 `v0.7.0` 后需新建或变基 Campaign，无法直接续跑旧版工作区。
- 详细参数与迁移步骤见 [升级说明](upgrade-notes.md) 与 [配置与状态](configuration.md)。
