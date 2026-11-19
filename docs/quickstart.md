# 同事快速上手

1. 按 [README](../README.md) 在 Linux 安装 v0.6.0 对应的源码或 wheel，运行 `oak-forge doctor`。
2. 执行 `oak-forge init ./demo --fixture`，再依次 `infra plan --project ./demo`、`infra start --project ./demo --campaign ./run`、`infra run --campaign ./run`。
3. 预期 baseline 公开数值失败、repair-numerics 通过。检查两份 outcome、独立 evaluate receipt 和 experience 草稿；CPU 数字不能作为 NPU 性能结果。
4. 新建真实项目：`oak-forge init ./target --kind inference_acceleration`。按 [领域合同](infra-contract.md) 配 task、tools、资产清单和 Skill；`infra plan` 的 issues 清零后再冻结。新项目默认带一份空的 `discipline`：`infra plan` 会标出工具脚本里吞掉异常或忽略退出码的位置，implement 工具要在输出里写 `sources` 和 `report`，规则见领域合同的“编码纪律”。
5. 编程/编译/部署脚本由项目提供，参考 [Worker SDK](worker-guide.md)。首个平台接口见 [V81 接入](npu-adapter.md)。
6. 用 `infra run --campaign ./run --detach` 后台执行，`infra status` 看结果，具体阶段用 `context --workspace ./run/candidates/ID --stage PHASE` 交接。
7. 状态为 `needs_review` 时看 `failure_class`：`infrastructure` 是工具或环境故障，排除后 `infra retry-stage --campaign ./run --reason "..."` 再 `infra run`；`final` 是终验不达标，不能重试。全部字段和命令见 [配置与状态参考](configuration.md)。

目录含空格受支持。冻结后保持路径与输入；若改实现驱动、参考或验收，创建新 Campaign 并保留旧结果。错误诊断先读 job/command 回执，不重放不确定的外部操作；环境故障排除后用 `infra retry-stage` 在原 Campaign 重试失败阶段。

v0.2 的通用五角色样例改为显式 `init PATH --template cpu-fixture`，其原有底层 workflow 接口保留。
