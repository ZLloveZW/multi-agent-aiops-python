# 从三次异常到一次人工审批

在 `python/` 下执行 `python demo.py approve`。示例使用测试时钟与临时数据库，结束后清理。

1. 在 [monitor_agent.py](../../python/agents/monitor_agent.py) 的 `process` 查看历史序列。网关和订单服务各有 20 个正常样本。新异常先参与投票，异常样本不进入历史。
2. 在 `_aggregate` 查看相同指纹的计数。网关告警出现两次，订单告警出现一次，两个服务共享同一 Trace。窗口到期后 [orchestrator.py](../../python/core/orchestrator.py) 只发起一次排查。
3. 在 [rca_agent.py](../../python/agents/rca_agent.py) 查看诊断依据。网关是首发服务，订单服务是被告警的下游。演示图记录了订单发布变更，规则推荐回退版本。
4. 在 [heal_policy.py](../../python/agents/heal_policy.py) 查看动作的最低级别。版本回退即使风险很低也至少需要 L1。反向 BFS 得到订单服务和网关两个节点。
5. 在 [heal_agent.py](../../python/agents/heal_agent.py) 查看 `_approve`。LangGraph 把检查点写入 SQLite。示例关闭原编排器并重建，使用相同事件 ID 恢复。只有批准的计划才进入 `_execute`。
6. 在 [remediation.py](../../python/core/remediation.py) 查看资源版本与验证。批准后版本从 3 变成 2。改用 `python demo.py rollback` 回放持续高 CPU，验证失败会把版本恢复为 3，事件保持未解决。

测试可运行 `python -m pytest -q tests/test_monitor.py tests/test_heal.py`。详细配置见 [架构说明](../architecture.md)。
