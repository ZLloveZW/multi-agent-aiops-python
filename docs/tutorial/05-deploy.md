# 05　在本机启动和排查 API

[上一篇　服务依赖图](04-knowledge-graph.md) · [教程目录](README.md) · [故障排查问答](../interview/interview-qa.md)

**目标**　先用不调用外部模型的方式验证检测和事件接口，再按需接入真实诊断。所有命令从仓库根目录执行。首次使用请先完成[轻量安装](01-getting-started.md)。

也可先用[控制台与容器部署指南](../deployment.md)从界面查看事件。下面的练习使用未预置演示数据的实例。

## 1. 启动一个干净的本地实例

使用未设置外部诊断、探针和拓扑变量的终端，确认根目录的 `.env` 中也没有这些配置。如果已经有常驻服务，请为本次练习单独指定一个未使用的 `AIOPS_STATE_DB` 文件。

**Linux 或 macOS**

```bash
python/.venv/bin/python -m uvicorn api.main:app --app-dir python --host 127.0.0.1 --port 8000 --workers 1
```

**Windows PowerShell**

```powershell
.\python\.venv\Scripts\python.exe -m uvicorn api.main:app --app-dir python --host 127.0.0.1 --port 8000 --workers 1
```

这里 `--app-dir python` 用于定位应用模块，工作目录仍是仓库根目录。上述命令默认从仓库根目录读取 `.env`，并使用根目录的 `aiops.sqlite`。若按[独立 API 指南](../api.md)先进入 `python/` 再启动，默认文件位置会随工作目录变化。需要重启续批时，建议显式设置绝对路径。

只启动一个 worker。基线、静默表、未关闭窗口和正在进行的排查由进程保存。增加 worker 会让同一条序列的数据落到不同进程。练习结束后用 Ctrl+C 停止服务。

## 2. 从另一个终端做四项检查

访问 [交互式文档](http://127.0.0.1:8000/docs) 或在仓库根目录启动 `python/.venv/bin/python`。Windows 使用 `.\python\.venv\Scripts\python.exe`。将以下代码粘贴到解释器中。

```python
import httpx

client = httpx.Client(base_url="http://127.0.0.1:8000", timeout=110, trust_env=False)
print(client.get("/health").raise_for_status().json()["status"])
print(client.get("/api/v1/topology/order-service/dependencies").raise_for_status().json()["impact_score"])
data = {"values": [40, 41, 42] * 7, "current_value": 95}
result = client.post("/api/v1/anomaly/detect", json=data).raise_for_status().json()
print(result["is_anomaly"])
case = client.post("/api/v1/incidents/trigger", json={}).raise_for_status().json()
print(case["status"], case["rca"]["metadata"].get("reason"))
client.close()
```

使用默认演示拓扑且没有配置诊断引擎时，应看到以下输出。

```text
healthy
0.182
True
manual_review holmes_not_configured
```

- `healthy` 只说明 API 能应答。`0.182` 对应订单服务的影响比例。
- `/api/v1/anomaly/detect` 使用本次请求携带的历史进行一次检测，不会给持续监控序列预热或创建事件。
- `/api/v1/incidents/trigger` 传入空 JSON 对象 `{}` 会直接构造演示告警并发起调查。缺少诊断配置时，流程按设计转人工。要验证真实窗口，请按[连续指标示例](../api.md)逐点提交服务名、指标名和读数。

## 3. 接入诊断和审批

先停止第一步的实例，避免端口冲突。以下命令分别用于安装并验证完整联调、启动常驻服务。两条命令之间需要完成[模型与工具配置](../diagnosis.md)。

```bash
python run_three_agents.py --setup
```

准备配置目录中的 `config.yaml`，在启动终端配置所需的只读数据源，并设置独立的 `AIOPS_APPROVAL_TOKEN`。使用外部模型会发送诊断上下文，可能产生费用。

```bash
python run_three_agents.py --serve
```

`--serve` 同时启动本地诊断进程和 API。在 `GET /` 的响应中检查 `rca_transport` 是否为 `local`。此时诊断进程直接运行仓库内的推理代码。API 进程工作目录为 `python/`。若需要技能候选与人工发布流程，可改用 `--serve --auto-skills`，按[技能审阅指南](../auto-skills.md)操作。

收到 `pending_approval` 后，先用 `GET /api/v1/incidents/{incident_id}` 核对证据、受影响服务、动作与预演。再按[审批客户端示例](../api.md)提交 `approved`、`digest` 和 `reason`。摘要取自本次响应的 `heal.plan_digest`，口令通过 Bearer 请求头发送。

## 4. 按现象定位问题

| 现象 | 先检查什么 |
| --- | --- |
| 一直显示 `warming_up` | 同一序列是否已有 20 个历史点，标签是否频繁变化 |
| 一直显示 `collecting` | 从首发开始是否经过完整窗口，默认 60 秒。用返回的事件 ID 查询 |
| `manual_review` | 先看 `rca.metadata.reason`，再看 `heal.level` 和 `audit`。没有可靠诊断和 L2 人工处置都会出现这一状态 |
| 审批返回 503 或 403 | 503 表示服务未配置审批口令，403 表示请求口令不匹配 |
| 审批返回 409 | 原计划摘要不匹配，或该事件已不在等待审批。重新查询后核对 |
| 审批后得到 `stale` | 计划复核失败，检查依赖变化、风险等级、置信度门槛和资源版本 |
| `circuit_open` | 同服务同动作连续失败触发熔断，默认冷却 60 秒。冷却后要有下一次尝试才会试探 |
| 重启后找不到事件 | 核对数据库绝对路径。待审批检查点可恢复，尚未关闭的收集窗口不会保留 |

查询接口面向可信本地环境，审批使用共享口令。请保持回环地址绑定。`resolved` 默认仅表示沙箱读回了期望资源状态，可选的[业务健康探针](../operations.md)会额外检查错误率和延迟。

## 5. 回归检查

```bash
python/.venv/bin/python -m pytest -q
```

根目录 [pytest.ini](../../pytest.ini) 将默认测试范围限定在 [python/tests](../../python/tests/)。[项目场景评测和上游用例库](../rca-evaluation.md)另有入口，不能把自动化测试通过率当成模型诊断准确率。
