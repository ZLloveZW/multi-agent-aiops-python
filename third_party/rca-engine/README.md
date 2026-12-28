# 根因分析引擎与原生评测

本目录收录第三方项目 [HolmesGPT](https://github.com/HolmesGPT/holmesgpt/tree/9b3654e2c05f10637bf9bb7cee6883762ed59b8d) 的 [0.49.0 版本](https://github.com/HolmesGPT/holmesgpt/releases/tag/0.49.0)。上游发布时会写入版本号，从源码运行可能显示 `0.0.0` 或 `dev-unknown`。

Copyright 2025 Robusta Dev LTD. Distributed under the [Apache License 2.0](LICENSE).

## 从哪里开始

| 目的 | 入口 |
| --- | --- |
| 复现网关和订单服务告警，配置自己的模型 | [根因分析配置与排查](../../docs/diagnosis.md) |
| 查看应用如何直接调用推理库 | [本地诊断进程](../../python/integration/native_engine.py) |
| 了解告警聚合、证据校验与沙箱自愈 | [项目架构与源码分工](../../docs/architecture.md) |
| 区分项目场景与上游测试结果 | [评测说明](../../docs/rca-evaluation.md) |

## 目录说明

- [推理库](holmes/)包含上游的多轮推理、提示词和工具。上游 Python 包、`server.py`、`pyproject.toml` 和许可证保留原文。项目的适配逻辑位于本目录之外，详见[组件来源与许可](../../THIRD_PARTY_NOTICES.md)。
- [原生评测](tests/llm/)和配套的 pytest 工具、报告生成器、基准脚本来自同一上游提交。共收录 307 个用例定义，其中调查与问答 294 个、上下文压缩 7 个、健康检查 6 个。

## 核对评测用例

在仓库根目录运行 `python run_three_agents.py --setup --collect-evals`。命令根据 [SHA-256 清单](../../python/evaluation/native-assets.json)下载或校验 24 个仅保存在本机的附件，然后列出测试，不执行故障场景。准备完成后，[上游样例目录](https://github.com/HolmesGPT/holmesgpt/tree/9b3654e2c05f10637bf9bb7cee6883762ed59b8d/tests/llm/fixtures)对应的 Git tree ID 为 `249d6d1565f4d70e9597d772eee376cc55a56c15`。

附件包含凭据样例和对话记录，请勿提交。部分上游测试会创建和删除 Kubernetes 资源，项目日常测试默认跳过本目录。
