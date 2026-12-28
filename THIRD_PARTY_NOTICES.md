# 第三方组件与许可

## 根因分析引擎与评测套件

本仓库集成 [HolmesGPT](https://github.com/HolmesGPT/holmesgpt) 0.49.0 的运行时与评测代码。上游版本固定在 [9b3654e](https://github.com/HolmesGPT/holmesgpt/tree/9b3654e2c05f10637bf9bb7cee6883762ed59b8d)。感谢上游作者与贡献者。

- [随仓库提供的源代码](third_party/rca-engine/)保留上游版权与 [Apache License 2.0](third_party/rca-engine/LICENSE)。多轮推理、内置工具、原生技能加载、原生评分器与 [307 个运维评测用例](third_party/rca-engine/tests/llm/fixtures/)来自上游。
- [本地推理入口](python/integration/native_engine.py)沿用[上游服务入口](third_party/rca-engine/server.py)中的消息构造、工具调度与响应结构，直接调用随仓库提供的 Python 库。
- 本项目在上游引擎外实现告警检测与聚合、拓扑更新、诊断适配与证据校验、只读数据接口、本地技能工作流、审批和沙箱处置。具体模块见[源码分工](docs/architecture.md#源码分工)。
- [上游公开评测参考](python/evaluation/deepseek-reference.json)对应一次 22 项快速测试。项目自建场景和上游用例分开统计，详见[评测说明](docs/rca-evaluation.md)。

## 其他依赖

应用依赖与版本见 [requirements-core.txt](python/requirements-core.txt)，评测依赖见 [evaluation/requirements.txt](python/evaluation/requirements.txt)。各组件遵循各自的许可证。项目自有代码采用 [Apache License 2.0](LICENSE)。第三方材料保留原有署名、许可和适用条件。
