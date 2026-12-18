# 从三次异常到一次人工审批

在 `python/` 下执行 `python demo.py approve`。默认示例使用离线诊断响应、测试时钟和临时数据库。验证官方服务时请按[接入指南](../holmesgpt.md)运行联调脚本。

1. 在 [monitor_agent.py](../../python/agents/monitor_agent.py) 的 `process` 查看历史序列。网关和订单服务各有 20 个正常样本。新异常先参与投票，异常样本不进入历史。
2. 在 `_aggregate` 查看相同指纹的计数。网关告警出现两次，订单告警出现一次，两个服务共享同一 Trace。窗口到期后 [orchestrator.py](../../python/core/orchestrator.py) 只发起一次排查。
3. 在 [rca_agent.py](../../python/agents/rca_agent.py) 查看诊断依据。网关先告警，订单服务随后告警。[holmes.py](../../python/core/holmes.py) 把整个窗口交给 HolmesGPT。离线样例返回订单服务 v3 与 v2 的 CPU 对照。适配器在工具结果中核验引用和目标后，传递版本回退建议。
4. 在 [heal_policy.py](../../python/agents/heal_policy.py) 查看动作的最低级别。版本回退即使风险很低也至少需要 L1。反向 BFS 得到订单服务和网关两个节点。
5. 在 [heal_agent.py](../../python/agents/heal_agent.py) 查看 `_approve`。LangGraph 把检查点写入 SQLite。示例关闭原编排器并重建，使用相同事件 ID 恢复。只有批准的计划才进入 `_execute`。
6. 在 [remediation.py](../../python/core/remediation.py) 查看资源版本与验证。批准后版本从 3 变成 2。改用 `python demo.py rollback` 回放持续高 CPU，验证失败会把版本恢复为 3，事件保持未解决。

测试可运行 `python -m pytest -q tests/test_monitor.py tests/test_holmes.py tests/test_heal.py`。详细配置见 [架构说明](../architecture.md)。
