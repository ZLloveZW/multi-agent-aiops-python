# 03　从诊断建议到一次可恢复的审批

[上一篇　告警如何变成事件](02-event-driven.md) · [教程目录](README.md) · [下一篇　服务依赖图](04-knowledge-graph.md)

**目标**　追踪订单服务的修复建议，找出即使模型很有信心，系统也必须停下来的位置。

## 1. 先排查，再决定能否处置

[诊断适配器](../../python/agents/rca_agent.py)整理仍活跃的告警、首发服务和依赖图候选，交给[诊断客户端](../../python/core/rca_client.py)。轻量演示会直接回放响应。想看到真正的工具请求，请从仓库根目录运行完整联调。

```bash
python run_three_agents.py --setup
```

联调使用脚本模型。它按预设顺序读取排障指南和只读数据，真实模型可以根据上一步的观测继续选择工具。这种边观察、边决定下一步的方式称为 ReAct。

| 问题 | 此例中的线索 | 线索的作用 |
| --- | --- | --- |
| 订单服务部署了什么版本？ | `ops_cmdb` 返回当前版本 v3、旧版本 v2 | 给出对照对象，单独不能证明发布引起故障 |
| 两个版本是否都高？ | 指标查询显示 v3 CPU 为 95%，v2 为 41% | 支持继续调查版本差异 |
| 是请求量突增吗？ | `ops_logs` 返回请求量稳定时 v3 出现重试循环 | 提供另一条独立线索 |
| 建议采取什么动作？ | 目标 `order-service`，建议 `rollback` | 仅请求检查白名单中的动作，模型不能直接指定执行命令 |

[只读 MCP 服务](../../python/integration/ops_mcp.py)提供指标、日志和配置快照。完整联调还会调用内置的 PromQL 查询工具。[第三方组件说明](../../THIRD_PARTY_NOTICES.md)列出了推理引擎与本项目适配层的分工。

## 2. 对照一个必须拦住的反例

假设日志原文为 `order-service v3 CPU=41%, v2 CPU=41%`，诊断却写着 `v3 CPU=95%, v2 CPU=41%`。即使模型准确引用了原文，也不能据此放行。

1. `verified_evidence` 检查调用 ID 唯一、调用成功、引用是结果原文，并确认至少一条引用含完整目标服务名。
2. [check_consistency](../../python/core/evidence.py) 比对可识别的同服务、同版本百分比。本例偏差 54 个百分点，超过容差 1 个百分点。
3. 结果进入 `manual_review`，原因是 `contradictory_evidence`。此时不会产生自愈动作。

一致性检查覆盖有限的指标和明确否定表述。未发现冲突也不能证明因果。目标越界、证据不足、置信度低于默认 0.7 或没有可用动作都会阻止自动处置。

## 3. 手算一次审批等级

[策略表](../../python/agents/heal_policy.py)给每个动作设置最低等级，同时计算动态等级，最后取更严格的一个。假设当前是 UTC 14 时，订单服务第一次执行版本回退。

| 因子 | 本次取值 | 权重 | 加权值 |
| --- | ---: | ---: | ---: |
| 影响范围 | 2 / 11 | 0.30 | 0.054545 |
| 操作风险 | 0.6 / 0.6 | 0.25 | 0.250000 |
| 变更时间 | 0 | 0.20 | 0 |
| 历史失败率 | 无记录，取 0.1 | 0.15 | 0.015000 |
| 服务关键度 | 0.9 | 0.10 | 0.090000 |
| 合计 | | | **0.409545** |

分数大于 0.3 且不超过 0.5，对应 L1。`rollback` 的最低等级也是 L1。若在 UTC 8 至 22 时以外执行，时间因子增加 0.25，加权后总分为 0.459545，仍需人工确认。影响比例超过默认 20% 时直接进入 L2。

## 4. 沿着实际分支走一遍

```mermaid
flowchart TD
    A[诊断建议] --> B{"证据和动作通过核验？"}
    B -->|否| H[转人工排查]
    B -->|是| C[计算风险与最低等级]
    C -->|L2| H
    C -->|L0 或 L1| D{"沙箱预演通过？"}
    D -->|否| X[阻止执行]
    D -->|是| E{"需要 L1 审批？"}
    E -->|是| F[保存检查点并等待决定]
    F -->|拒绝| R[结束且不写资源]
    F -->|批准| G[复核计划与熔断状态]
    E -->|L0 策略批准| G
    G -->|计划失效或熔断| X
    G -->|允许| I[执行并验证]
    I -->|通过| J[已解决]
    I -->|失败且可逆| K[恢复原值]
    I -->|失败且不可逆| L[记录失败并交人工]
```

[自愈工作流](../../python/agents/heal_agent.py)中，`_plan` 先计算风险，随后预演允许继续的动作。L1 在 `_approve` 调用 `interrupt()`，使用事件 ID 作为 LangGraph 的线程 ID。审批携带原计划的摘要，恢复时通过 `Command(resume=...)` 继续。

**审批通过后仍可能停止。** 若等待期间新增调用方，`_execute` 会发现影响列表改变，将旧计划标为 `stale`。即使影响列表没变，[执行器](../../python/core/remediation.py)还会复核资源版本和熔断状态。验证失败时，可逆动作恢复原值，重启实例等不可逆动作记录 `verification_failed`。

## 5. 运行三个反例

```bash
python/.venv/bin/python -m pytest -q python/tests/test_rca_client.py::test_contradictory_quote_stops_auto_heal
python/.venv/bin/python -m pytest -q python/tests/test_topology.py::test_new_caller_invalidates_pending_approval
python/.venv/bin/python -m pytest -q python/tests/test_heal.py::test_rollback_breaker_and_recovery
```

分别检查错误结论被拦截、等待期间拓扑变化、验证连续失败后的熔断与恢复。

## 6. 单独验证技能和诊断评测

回到仓库根目录，在完成完整联调安装的环境里运行。第二条命令还会安装评测依赖。两个实验都使用脚本模型和合成数据，不会向真实服务执行处置。

```bash
python run_three_agents.py --skill-demo
python run_three_agents.py --setup --eval --compare
```

| 实验 | 查看哪些输出 | 怎样解读 |
| --- | --- | --- |
| 技能演示 | `created=3`、`patched=5`、`replays=16` | 从 5 份旧技能开始，在临时目录直接创建和修订，再跑 8 次正例和 8 次反例 |
| 项目技能对照 | 两组 `cases` 均为 6，`skill_hits` 分别为 6 和 0，`expected_routes` 均为 6 | 同一批场景在有无项目技能时都完成预设流程。脚本控制了工具选择，不能据此推断真实模型的能力变化 |

常驻模式的技能改动先进入候选区，审阅和回放通过后再发布，详见[技能审阅和回放](../auto-skills.md)。上述对照仅使用[项目的六个场景](../../python/evaluation/cases.json)。关于真实模型、评分方法和上游用例，请参阅[评测说明](../rca-evaluation.md)。
