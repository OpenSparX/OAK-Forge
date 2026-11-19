# Qualcomm V81 接入接口

首个领域接口针对 QAIRT/HTP V81。框架提供任务合同、适用性路由、平台身份门槛、租约和测量证据验证；实际 SDK 调用、编译器 flags、模型导出、设备 runner 和 profiler 由项目接入。当前没有可开箱运行所有 V81 模型的后端。

## 接入步骤

1. `oak-forge init PATH` 生成 V81 模板。`connection_label: SA8397` 是提示；用真实探测填 soc_model、SDK 和后端版本。
2. 提供工作负载、参考和 IO/状态清单，绑定公开/终验数据及每文件 SHA。核对准备端、量化端、编译端和 native 的相同 token/position/layout/精度语义。
3. 注册 inventory/reference/profile/hypothesis/implement/compile/deploy/public_quality/public_performance/evaluate 前台脚本。编译部署任务省略 implement。命令用参数数组，不猜测特定 SDK flags。
4. inventory 输出实际 backend、soc_model、sdk_version、htp_arch、backend_version，以及 scope/protocol/evidence。框架要求身份与冻结目标一致；版本相等只是当前模板的保守门槛，不是厂商兼容性证明。需要异版本组合时先建立新的平台适配与验证合同。V81 以外的后端在 `task.json.adapters` 声明身份字段，见 [领域合同](infra-contract.md)。
5. reference 建立等价路径；profile 收集原始 trace/放置；实现与编译输出需绑定源码/产物身份；部署使用新 staging，板端逐文件核验。
6. public_quality 检查完整所需输出和状态边界；public_performance 按固定预热、重复与计时范围采样；evaluate 采用独立实现/数据，产生 [领域测量协议](infra-contract.md) 所需字段。

## 资源与进程

`project.json.resources` 定义运行时锁路径；`tools.json.PHASE.resources` 引用资源名。示意：

```json
{"resources": {"board-v81": "/path/to/shared-locks/board-v81.lock"}}
```

把 deploy、板测、清理等所有可能干扰同一设备的操作纳入同一个锁。资源锁路径需在所有协调实例间一致。训练/编译确需 GPU 时显式注册所需设备；框架测试不会申请真实 GPU/ADB。

已有 `probe --adb PATH --serial SERIAL --output FILE` 可记录基础探测，但不足以证明整条 QAIRT/V81 链路兼容。设备重连、NPU native 作业生命周期、后台 board runner 和电源管理需要项目额外证据；host timeout 不能证明板端已停。

## 经验适用范围

方法可迁移：先验证数值/状态合同；沿 adapted → prepared → quantized → compiled → native 找首个偏差；隔离编译缓存；收集每文件 SHA；分开报告 native、host 和服务端延迟；RSS 不等于 DSP 内存。

不可直接推广：某个模型的 KV 布局、某个 SDK flags、FP16/AR32 配方、SoC 数字或历史 V68/V81 记录。`qairt-v81-workflow` 命中后仍要查本地 SDK 文档和实际设备。历史 Gemma 实验资产不进入本仓库。
