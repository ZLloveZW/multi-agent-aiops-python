# 运行时拓扑和业务验证

默认演示使用内置依赖图和临时资源。常驻 API 可以选择启用下面两项能力。故障修复只操作本地沙箱。拓扑发布需要单独启用。

## 让三个 Agent 使用同一张依赖图

服务名需要和指标中的 `target_service` 一致。一个实例仅处理一个环境，跨环境同名服务应分开部署。以下示例在仓库根目录执行，并假设已按[启动指南](diagnosis.md)配置本地诊断进程。

```bash
export AIOPS_TOPOLOGY_DIR="$PWD/.topology"
mkdir -p "$AIOPS_TOPOLOGY_DIR"
cp python/integration/cmdb.example.json "$AIOPS_TOPOLOGY_DIR/cmdb.json"
export OPS_CMDB_FILE="$AIOPS_TOPOLOGY_DIR/cmdb.json"
python run_three_agents.py --serve
```

用 `GET /api/v1/topology/order-service/dependencies` 查看直接依赖和影响范围。示例清单很小，影响比例可能超过自动处置上限。请使用完整服务清单来计算爆炸半径。

| 输入文件 | 用途 |
| --- | --- |
| `cmdb.json` | 必需。用服务名作为键，`dependencies` 数组列出下游。清单中的边不会因长时间没有调用而过期。显式移除后仍有活跃 Trace 证据的边会保留。 |
| `traces.json` | 可选。单份 OTLP JSON 请求体，顶层为 `resourceSpans`。只处理读取到的快照，建议上游写入相互重叠的滚动批次。 |
| `collector.json` | 可选。包含 `healthy` 布尔值和 `timestamp` Unix 秒数。缺少健康心跳时停止累计过期确认时间。 |
| `topology.sqlite` | 应用自动创建。保存短期 Span 索引、边首次和最近观测时间以及生命周期状态，不保存完整日志或 SQL 文本。 |

向目录写入 JSON 时先写临时文件，再在同一目录原子替换。每份输入最大 16 MiB。默认每 60 秒读取一次，可设置 `AIOPS_TOPOLOGY_POLL_SECONDS`。启动时显式配置的数据源必须可用。运行时读取或解析失败，会记录错误并继续使用上一份完整快照。这里读取文件，不提供 OTLP 网络接收器。

同时启用 `AIOPS_USE_NEO4J=true` 时，程序先只读加载 Neo4j 中的服务和 `DEPENDS_ON` 关系，再合并文件数据。该读取开关不会启用写入。只使用 Neo4j 时不需要文件目录。`OPS_CMDB_FILE` 单独用于只读排障工具，不会自动启用拓扑更新。

### 验证调用链增量更新

在第二个终端进入仓库根目录，保持上面的 `AIOPS_TOPOLOGY_DIR`。下例仅用于空白演示目录，若已有同名输入文件会停止。

```python
import json
import os
import time
from pathlib import Path

folder = Path(os.environ["AIOPS_TOPOLOGY_DIR"])
now = time.time_ns()

def group(name, kind, span, parent=""):
    attr = {"key": "service.name", "value": {"stringValue": name}}
    item = {"traceId": "1" * 32, "spanId": span, "parentSpanId": parent,
            "kind": kind, "endTimeUnixNano": str(now)}
    return {"resource": {"attributes": [attr]}, "scopeSpans": [{"spans": [item]}]}

batch = {"resourceSpans": [
    group("api-gateway", 3, "a" * 16),
    group("order-service", 2, "b" * 16, "a" * 16),
]}
with (folder / "traces.json").open("x", encoding="utf-8") as out:
    json.dump(batch, out)
```

下次刷新后，订单服务的调用方中应出现 `api-gateway`。同一 Trace 内按父子 Span ID 匹配 CLIENT 和 SERVER。允许两端分批到达，短期索引保留一小时。数据库 CLIENT Span 还可用 `db.system.name` 或 `db.system` 配合 `server.address` 或 `net.peer.name` 识别依赖。数据库节点按主机名区分，同主机多实例需上游预先统一命名。

### 长时间没有调用的依赖

1. Trace 边默认 24 小时无新调用后标记为 `suspect`，仍参与遍历。低频业务可以调大 `AIOPS_TRACE_TTL_HOURS`。
2. 每条疑似边约每小时检查一次。采集器的心跳和调用方的 Span 都需在最近一小时内。任一缺失、采集异常或检查间隔过长时重新开始计时。
3. 连续确认 48 小时后将 Trace 边标为 `expired`，保留记录，后续新调用可恢复。CMDB 或 Neo4j 仍声明的边继续存在。
4. 更新依赖后，审批恢复时会重新计算影响范围。调用方列表或影响比例改变时，计划标记为 `stale`，需重新调查。

## 验证处置后的业务读数

未设置 `AIOPS_HEALTH_PROBE_URL` 时，常驻服务仅校验沙箱资源回读。配置后，执行器写入模拟资源，再向指定的可信健康接口发送一次 GET 请求，参数为 `service` 和 `since`（采样起点，Unix 秒）。接口需自行获取该时刻以后的实际读数，返回以下结构。

```json
{
  "service": "order-service",
  "observed_at": 1797000000.25,
  "requests": 120,
  "error_rate": 0.002,
  "p99_ms": 183
}
```

示例时间只展示格式。探针必须返回当前采样时间，时间过早、晚于当前时钟、服务不符、无请求、超时或格式异常均视为失败。默认要求错误率不超过 1%，P99 不超过 500 毫秒。可用 `AIOPS_HEALTH_MAX_ERROR_RATE`、`AIOPS_HEALTH_MAX_P99_MS` 和 `AIOPS_HEALTH_TIMEOUT`（默认 2 秒）调整。

失败时可逆动作恢复原值，不可逆动作转人工。探针在 SQLite 写事务内运行，应使用快速的本地接口。沙箱不会改变外部服务，探针读数也无法证明变化由这次处置引起。


## 发布隔离的拓扑副本

默认不向外部数据库写入。先设置非空的 `AIOPS_TOPOLOGY_DIR` 和可用的 `cmdb.json`。配置 `AIOPS_NEO4J_URI`、`AIOPS_NEO4J_USER` 和 `AIOPS_NEO4J_PASSWORD` 后，使用 `AIOPS_NEO4J_PUBLISH=true` 启用发布。一个 `AIOPS_NEO4J_SCOPE`（默认 `sandbox`）只使用一个写入进程。

每次发布在同一事务中更新本作用域的 `AIOpsSnapshot`、`AIOpsService` 和 `AIOPS_DEPENDS_ON`。只保存服务名、边来源、状态及可用的首次和最近观测时间，不写入原始 Span、日志或任意 CMDB 属性。失效的边标记为不活跃，再次出现时恢复。只读库存查询仍使用 `Service` 和 `DEPENDS_ON`，不会把历史镜像当作新的依赖读回。发布失败不阻断内存图的使用，下次有效刷新会再试。

在 Neo4j Browser 中核对当前有效依赖，可按自己的作用域修改查询。

```cypher
MATCH (a:AIOpsService {scope: 'sandbox'})-[r:AIOPS_DEPENDS_ON {active: true}]->(b:AIOpsService)
RETURN a, r, b
```

[容器接入示例和监控指标](deployment.md)
