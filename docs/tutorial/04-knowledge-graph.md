# 04　同一张服务图，两个遍历方向

[上一篇　从诊断到审批](03-agent-design.md) · [教程目录](README.md) · [下一篇　启动与排查 API](05-deploy.md)

**目标**　从网关告警找到值得排查的下游，再从拟修改的服务反查可能受影响的调用方。

## 1. 先读懂一条边

`A DEPENDS_ON B` 表示 A 依赖 B，箭头指向被调用方。下面只画了[演示图](../../python/core/knowledge_graph.py)的一部分，后面的计算使用完整图。

```mermaid
flowchart TD
    G[api-gateway] --> O[order-service]
    G --> I[inventory-service]
    O --> P[payment-service]
    O --> I
    P --> M[mysql-primary]
    I --> M
    P --> R[redis-cache]
```

- **正向查原因**　网关和订单同时告警时，沿箭头向下找。支付和数据库即使没有报警，也可能影响两个服务。
- **反向查影响**　准备修改支付服务时，逆着箭头找到订单和网关。支付服务自己也在影响集合内。

同一个数据库可以通过多条路径到达。遍历时用已访问集合去重，避免环路和重复计数。

## 2. 用代码算出两个答案

完成[首次安装](01-getting-started.md)后，从根目录进入 `python`，启动应用解释器。Windows 下可使用 `.venv\Scripts\python.exe`。

```bash
cd python
.venv/bin/python
```

在解释器中粘贴以下代码。完成后执行 `exit()`，再在终端运行 `cd ..` 回到仓库根目录。

```python
from core.knowledge_graph import create_demo_knowledge_graph
from agents.rca_agent import topology_context

graph = create_demo_knowledge_graph()
alerts = ["api-gateway", "order-service"]
candidates = topology_context(graph, alerts, depth=5)
print([(x["service"], x["coverage"]) for x in candidates[:3]])
print(len(graph.services()))
print(graph.reachable("order-service", upstream=True))
print(graph.reachable("payment-service", upstream=True))
```

预期输出如下。

```text
[('order-service', 2), ('inventory-service', 2), ('user-service', 2)]
11
['order-service', 'api-gateway']
['payment-service', 'order-service', 'api-gateway']
```

[候选排序](../../python/agents/rca_agent.py)从每个已知告警服务分别做广度优先搜索（BFS），起点自身也计入。覆盖度 `coverage` 是能到达候选节点的告警服务数。覆盖度相同时，优先选择总跳数更少的节点，再按服务名排序。默认最多向下 5 跳，最多保留 40 个候选。

订单服务从自身出发是 0 跳，从网关出发是 1 跳。库存服务从这两个起点出发各需 1 跳。因此订单排在库存之前。这个排名缩小了查证范围，最终判断仍要核对指标和日志。

| 变更目标 | 反向可达节点数，含自身 | 影响比例 | 对默认策略的影响 |
| --- | ---: | ---: | --- |
| 订单服务 | 2 | 18.2% | 继续看加权风险和动作最低等级 |
| 支付服务 | 3 | 27.3% | 超过 20%，直接 L2 转人工 |

这里分母是完整图中的 11 个服务及依赖组件。部署主机不参与计算。自愈反查使用 `reachable(..., upstream=True)`，不受诊断的 5 跳上限限制。

## 3. 调用链如何变成依赖边

**Trace** 表示一次请求经过的整条链路，**Span** 表示链路中的一段操作。调用方记一条 CLIENT，接收方记一条 SERVER。下表使用缩写展示标识，实际输入应遵循 OTLP JSON 格式。

| 服务 | Trace ID | Span ID | Parent Span ID | 类型 |
| --- | --- | --- | --- | --- |
| 网关 | T1 | A | 上一段 | CLIENT |
| 订单 | T1 | B | A | SERVER |
| 另一个服务 | T2 | C | A | SERVER |

[拓扑索引](../../python/core/topology.py)使用 Trace ID 与 Span ID 联合定位父记录。第二行能匹配第一行，于是得到网关到订单的依赖。第三行的 Trace ID 不同，不能据此创建边。短期索引保留约一小时，可拼接不同批次到达的两端。

Redis 和数据库可能只有客户端记录。此时读取数据库类型属性 `db.system.name` 或 `db.system`，再用 `server.address` 或 `net.peer.name` 识别目标主机。当前按主机名归并，同主机多实例需要在导出前处理命名。

## 4. 运行时如何更新

| 数据源 | 启用方法 | 何时退出有效图 |
| --- | --- | --- |
| 内置演示图 | 未配置外部拓扑时使用 | 启用外部来源后改用外部快照 |
| Neo4j | `AIOPS_USE_NEO4J=true`，配置只读连接 | 后续有效快照不再声明该关系，且没有其他有效来源 |
| CMDB 服务清单 | `AIOPS_TOPOLOGY_DIR` 下的 `cmdb.json` | 以清单为准，无调用不会触发删除 |
| 调用链 | 同目录的 `traces.json` 及采集心跳 `collector.json` | 默认 24 小时未见调用后进入疑似过期，再经连续 48 小时健康观测后软删除 |

外部快照默认每 60 秒刷新。程序读取文件和可选的 Neo4j 快照，在内存合并，运行时刷新失败则保留上一张有效图。仅设置 `OPS_CMDB_FILE` 只会让诊断工具查询清单。启用文件拓扑还需要 `AIOPS_TOPOLOGY_DIR`。

疑似过期的边仍参与遍历。约每小时同时检查采集器心跳和调用方近期上报。任一缺失或检查长时间中断，会重置连续确认时间。过期记录保存在 `topology.sqlite`，更新的调用可以恢复它。其他来源仍声明的边继续可用。

## 5. 自己验证

```bash
python/.venv/bin/python -m pytest -q python/tests/test_topology.py
```

[测试文件](../../python/tests/test_topology.py)使用模拟时间验证跨批次匹配、采集异常、过期恢复和审批失效。想通过 API 观察调用方列表变化，可运行[文件快照示例](../operations.md)。
