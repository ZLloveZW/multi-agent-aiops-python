# 外部诊断服务兼容配置

本地启动、模型配置和排查步骤已移至[根因分析指南](diagnosis.md)。使用 `python run_three_agents.py --serve` 时可跳过本页。

## 连接独立部署的诊断服务

若已有独立服务，确认它支持工具调用、严格 JSON Schema 和返回工具结果。参照 [配置样例](../python/.env.example) 填写 `python/.env`。使用受保护的 HTTPS 服务。在 `python/` 激活项目虚拟环境并用下面的 uvicorn 命令只启动 AIOps。此模式不使用 `--serve`。

| 变量 | 作用 | 缺省值 |
| --- | --- | --- |
| `AIOPS_HOLMES_URL` | 服务基址，例如 `http://127.0.0.1:5050`，适配器自动拼接 `/api/chat` | 未配置，转人工 |
| `AIOPS_HOLMES_API_KEY` | 与服务端 `HOLMES_API_KEY` 一致，通过 `X-API-Key` 发送 | 不发送 |
| `AIOPS_HOLMES_MODEL` | 服务端已配置的模型别名 | 服务端默认模型 |
| `AIOPS_HOLMES_TIMEOUT` | 单次 HTTP 调查时限，单位秒 | 90 |
| `AIOPS_HOLMES_CONCURRENCY` | 每个编排器的并行请求数 | 3 |
| `AIOPS_HOLMES_MIN_CONFIDENCE` | 进入处置所需的模型自评置信度 | 0.7 |
| `AIOPS_RCA_MAX_DEPTH` | 顺着依赖查找候选的最大跳数 | 5 |
| `AIOPS_APPROVAL_TOKEN` | AIOps 的 L1 审批口令，独立于上面两类密钥 | 未配置，审批接口返回 503 |

```bash
python -m uvicorn api.main:app --host 127.0.0.1 --port 8000 --workers 1
```

`GET /` 中的 `holmes_configured` 只表示连接参数已设置。外部模式的 `rca_transport` 为 `http`。按 [API 示例](api.md) 提交指标，用 `GET /api/v1/incidents/{incident_id}` 查看调查状态、`rca.evidence` 和 `audit`。接入真实模型可能产生费用，诊断服务及模型提供商会收到告警字段或调查数据。敏感日志应在源侧脱敏。AIOps 不存整段工具会话，但会保存告警、诊断和引用片段。查询 API 仅供可信环境使用。

只有显式配置外部服务时才会向该地址发送告警。开启 `AIOPS_AUTO_SKILLS` 还需要对方实现 `/api/skill-chat`。本地诊断失败时不会切换到外部服务。

| 原因码 | 排查方法 |
| --- | --- |
| `holmes_not_configured` | 检查启动目录、服务基址与环境变量 |
| `holmes_http_401` | 核对客户端和服务端的密钥 |
| `holmes_unavailable`、`holmes_timeout` | 检查服务可达性、请求耗时与模型响应 |

[第三方组件、源码与许可](../THIRD_PARTY_NOTICES.md)
