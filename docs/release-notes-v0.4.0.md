# OAK-Forge v0.4.0 版本说明

v0.4.0 聚焦于从长程量化与算子优化闭环（如多级 KL/长生成评估漏斗与外置脚本提交工作流）提炼出的三项核心治理升级，同时完成核心模块解耦：

1. **多级漏斗条件晋级与收益递减早停（`acceptance.promote` & `budget.patience_candidates`）**
   - 支持在 `public_quality`（快筛代理层）或 `public_performance`（压测/防退化层）配置 `top_k`、`beats_incumbent` 与 `min_relative_gain`。未达晋级线的候选以 `E_NOT_PROMOTED` 提前结案，不消耗后续重算力阶段与 `holdout_uses` 留出集次数。
   - 支持 `budget.patience_candidates` 与 `budget.min_relative_gain`，连续多轮收益低于阈值时自动早停。

2. **外置提交源码纪律闭环与结构化配方差分（`submit --source --param` & `param_diff`）**
   - `infra submit` 新增 `--source PATH` 与 `discipline.require_submission_sources`，在提交入口拦截吞异常、常量门控与未声明兜底，交付记录明确写入 `discipline_reviewed`。
   - `infra submit` 新增 `--param KEY=VALUE` 与 `--diff-from ID`，`digest`、`resume` 与索引自动计算跨候选 `param_diff`。

3. **跨 Campaign 子任务检索与防篡改帕累托排行榜（`infra query --target leaderboard`）**
   - 新增零依赖项目级索引 `.oak-forge/index.sqlite`（可随时从 Campaign 目录重建），支持跨 Campaign 检索子任务、失败类别、开放笔记，以及多维指标帕累托前沿排行榜（`pareto_optimal`）。
   - 泛化 `catalog.py` 支持任意 `target.<field>` / `workload.<field>` 跨芯片 Skill 路由；拆解 `campaign.py`（抽出 `briefing.py`、`delivery.py`），并通过 `register_domain_hooks` 彻底消除 `workflow.py` 向上反向依赖。
