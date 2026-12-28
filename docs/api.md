# 本地 API 与人工审批

按[启动指南](holmesgpt.md)配置诊断服务。使用 `--serve` 时，在启动前配置 `AIOPS_APPROVAL_TOKEN`，然后直接使用下方客户端。若已有外部 HolmesGPT 服务，在 `python/.env` 配置 `AIOPS_HOLMES_URL` 和所需的 `AIOPS_HOLMES_API_KEY`，用以下命令在 `python/` 下单独启动一个 AIOps worker。审批口令独立设置。建议只绑定回环地址，保持 SQLite 路径固定，重启后才能读取同一个检查点。

**Windows PowerShell**

```powershell
$env:AIOPS_APPROVAL_TOKEN = python -c "import secrets; print(secrets.token_urlsafe(32))"
python -m uvicorn api.main:app --host 127.0.0.1 --port 8000
```

**Linux 或 macOS**

```bash
export AIOPS_APPROVAL_TOKEN="$(python -c 'import secrets; print(secrets.token_urlsafe(32))')"
python -m uvicorn api.main:app --host 127.0.0.1 --port 8000
```

打开 [交互式 API 文档](http://127.0.0.1:8000/docs)。也可以用下面的 Python 客户端，输入启动服务时设置的口令。若使用随机口令，可在启动前从本地终端查看并保管它。

```python
from getpass import getpass
import httpx

url = "http://127.0.0.1:8000/api/v1/incidents"
case = httpx.post(url + "/trigger", json={}, timeout=110).raise_for_status().json()
print(case["status"], case["rca"], case["heal"])
if case["status"] == "pending_approval":
    answer = input("核对方案后，输入 yes 批准，其他输入拒绝 ").strip()
    response = httpx.post(
        f"{url}/{case['incident_id']}/approval",
        headers={"Authorization": "Bearer " + getpass("审批口令 ")},
        json={"approved": answer == "yes", "digest": case["heal"]["plan_digest"],
              "reason": "本地演示复核"},
    )
    print(response.raise_for_status().json()["status"])
```

- 空请求体 `{}` 直接创建一条演示告警并调用配置的 HolmesGPT。真实数据源可能找不到对应异常，此时应转人工。仅通过证据、策略及预演检查的 L1 方案进入待审批。API 的沙箱资源会保留变更，再次触发会读取当前版本。若已没有更早的版本，预演会阻止执行。
- `GET /api/v1/incidents/{incident_id}` 查看聚合证据、风险因子、审批结果和审计记录。重启后可用原事件 ID 与方案摘要继续审批。
- 未配置口令时审批接口返回 503。无效口令返回 403。摘要不匹配或重复审批返回 409。口令代表一个共享值班角色，未实现多用户身份管理。
- API 默认只做沙箱资源回读校验，可另接[业务健康探针](operations.md)。`demo.py` 额外使用合成的 CPU 样本验证效果。两者都不能证明真实业务恢复。

## 提交连续指标

向 `POST /api/v1/incidents/trigger` 提交单个样本。也可以运行下面的示例。

```python
import httpx
from time import sleep

url = "http://127.0.0.1:8000/api/v1/incidents"
with httpx.Client(timeout=110) as client:
    for service in ["api-gateway", "order-service"]:
        for i in range(20):
            client.post(url+"/trigger", json={
                "target_service": service, "metric_name": "cpu_usage_percent", "metric_value": 40+i%3
            }).raise_for_status()
    for svc in ["api-gateway", "api-gateway", "order-service"]:
        event = client.post(url+"/trigger", json={
            "target_service": svc, "metric_name": "cpu_usage_percent",
            "metric_value": 95, "trace_id": "checkout-42"
        }).raise_for_status().json()
        print(event["incident_id"], event["status"])
    for _ in range(180):
        case = client.get(url+"/"+event["incident_id"]).raise_for_status().json()
        if case["status"] not in ("collecting", "investigating"):
            break
        sleep(1)
    print(case["status"], case["rca"], case["heal"])
```

监控端默认用首发后 60 秒收集告警。窗口关闭后，相同指纹默认在首次触发后的 300 秒内静默，连续正常样本可以提前解除静默，重复运行时请使用新的 Trace ID。可以用 `AIOPS_AGGREGATION_SECONDS` 和 `AIOPS_DEDUP_SECONDS` 调整。单次检测可用 `POST /api/v1/anomaly/detect`，传入 `values` 和 `current_value`。
