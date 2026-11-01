# 从安装到成功、拒收与恢复

本教程只使用 CPU fixture。先按根 README 安装并激活环境，全部命令在同一 Linux 主机上执行。目录必须全新，可将示例变量换成实际可写路径。

## 成功路径

```bash
export FORGE_PROJECT=/tmp/forge-first-project
export FORGE_WORKSPACE=/tmp/forge-first-run
oak-forge doctor
oak-forge init "$FORGE_PROJECT"
oak-forge plan "$FORGE_PROJECT/workflow.json" --workspace "$FORGE_WORKSPACE"
oak-forge context --workspace "$FORGE_WORKSPACE" --stage engineer \
  --output "$FORGE_PROJECT/handoff.json"
oak-forge run --workspace "$FORGE_WORKSPACE"
oak-forge status --workspace "$FORGE_WORKSPACE"
```

结果应为 completed、accepted true，五个阶段都 passed。检查 `receipts/evaluate.json` 的具体门槛和 `receipts/archive.json` 的制品 SHA。`runtime/jobs/` 留有每个角色实际执行的日志。

同一个 workspace 再 run 一次，job 数量和 `job.started` 事件数量应不变：

```bash
oak-forge jobs --root "$FORGE_WORKSPACE/runtime" events
oak-forge run --workspace "$FORGE_WORKSPACE"
oak-forge jobs --root "$FORGE_WORKSPACE/runtime" events
```

## 拒收路径

先创建另一个项目，在冻结前设置错误候选：

```bash
export FORGE_BAD_PROJECT=/tmp/forge-bad-project
export FORGE_BAD_WORKSPACE=/tmp/forge-bad-run
oak-forge init "$FORGE_BAD_PROJECT"
python - <<'PY'
import json, os
from pathlib import Path
p = Path(os.environ['FORGE_BAD_PROJECT']) / 'settings.json'
value = json.loads(p.read_text())
value['method'] = 'broken'
p.write_text(json.dumps(value, indent=2) + '\n')
PY
oak-forge plan "$FORGE_BAD_PROJECT/workflow.json" --workspace "$FORGE_BAD_WORKSPACE"
oak-forge run --workspace "$FORGE_BAD_WORKSPACE"
```

最后一条预期退出码为 1、needs_review、accepted false：evaluate 为 rejected，archive 仍 pending。即使工程 Worker 正常退出，错误计算也不能通过独立评测。

这个失败 fixture 供学习使用。真实任务修复需先定位原因，再用新的项目输入/候选和 workspace，不将旧失败覆写成通过。

## 后台与接管

从另一个新项目开始，先 plan，再 `run --detach`。终端关闭后重新登录，运行 `status` 和 `jobs status`。
如果只有 coordinator 停了，已提交的 supervisor 继续执行。`run` 同一 workspace 会恢复后续调度。

可用 `run --timeout 0.01` 在 CPU 示例中演示暂停调度：记录 paused 后，job 不自动取消；再次 run 可以继续。正在运行的 coordinator 会持有唯一锁，第二个 coordinator 会拒绝，不能把该拒绝当作任务失败。

## 将示例变为真实任务

保留项目结构，替换工程、审查和评测程序，填写目标资源锁，固定工具/输入文件。验收指标来自实际项目，不要沿用示例平方和的合同来证明模型或算子优化。
修改之后再创建新的冻结 workspace。先读 [Worker 指南](worker-guide.md)，让编程 Agent 读 [接手指南](agent-guide.md)。
