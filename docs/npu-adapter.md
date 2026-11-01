# 接入设备与真实模型

首版把任务运行在固定 Linux 执行主机上；可以通过 SSH 安装和运行，不要求把 SSH Key 或服务器地址写进产品仓库。依赖 SDK、模型的工具由项目注册为 Worker 命令。

先用明确的 adb 路径和 serial 读取设备信息：

```bash
oak-forge probe --adb /absolute/path/to/adb --serial YOUR_SERIAL --output /data/forge/device-probe.json
```

这只是只读 inventory，会保留命令的 stdout/stderr/returncode。芯片销售名、连接昵称和 `ro.soc.model` 可能不同。HTP 代际、SDK 兼容性、实际 accelerator placement 还需来自编译与执行 profile。历史实验的连接昵称为 SA8397，设备实际自报 SA8797P / V81，不能把昵称当作独立 SKU 的验证结果。

资源建议配置 `board`、`adb_transport`、`adb_control`、`adb_sync`、`gpu0`、`cpu_build`、`nas_transfer`。共享真实资源的所有合作 workspace 应引用同一锁文件。声明 `adb_control` 或 `adb_sync` 必须同时声明 `board`，runtime 会加入 transport 锁。归档传输和性能采样应避免竞争同一设备/总线。

Worker 可以是 Python、C++ 二进制、模型导出工具或外部工程 Agent 的 CLI。配置 argv 数组、超时、资源和输入哈希；不把任意字符串交给隐式 shell。编程 Worker 的新代码应作为下一轮的输入重新冻结，而不是覆盖正在评测的源码。

建议把真实任务拆成：inventory → FP parity → export → compile → deploy → public diagnostics → freeze → independent evaluate → archive。数值或状态异常先定位，停止盲目重复量化、编译和板测。

Gemma3 V81 参考 runner 源码与参数化构建工具位于 `references/gemma3-v81`。它需要用户合法取得、与 context 匹配的 SDK/NDK、context、embedding 与 tokenizer；这些资产都不在仓库中。源码是历史 C2 的模型专用参考，不是通用 QNN 模型执行器。

独立评测至少应确认：相同 tokenizer/IDs/position/mask/KV，完整 logits 数值，分段状态边界，功能保持，容量与越界，所有 decoder 和完整 lm_head 实际 HTP 执行。native TTFT、冷初始化和端到端文本链路分别报告；进程 RSS 不能推导 DSP 总内存。
