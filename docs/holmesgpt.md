# 用 HolmesGPT 排查聚合告警

本项目通过 [HolmesGPT 0.49.0 的 HTTP 服务](https://github.com/HolmesGPT/holmesgpt/blob/0.49.0/server.py) 调用 `POST /api/chat`。模型、工具集和数据源凭据由独立的 HolmesGPT 进程管理。AIOps 负责告警关联、证据核验、策略和审批。两个 Python 环境分别安装依赖。

| 入口 | HolmesGPT | 模型与数据源 | 适合验证 |
| --- | --- | --- | --- |
| `python demo.py approve` | 固定 HTTP 响应 | 无外部请求 | 快速查看告警、审批和回滚 |
| `python integration/holmes_smoke.py` | 官方服务和内置 Prometheus 工具 | 本机模拟模型与 Prometheus HTTP 接口 | 跨进程请求、工具调用、证据、审批和重启 |
| FastAPI 或 `python demo.py approve --live` | 已配置的服务 | 使用该服务的模型与工具 | 对接自己的环境。CLI 仍使用合成告警、临时沙箱及模拟审批 |

## 1. 启动官方服务做联调

以下命令使用 Python 3.12，从仓库根目录开始。建议在 Linux 或 WSL 中运行。首次安装需要访问 PyPI 和 GitHub。已有独立的 HolmesGPT 服务时，可直接按第 2 节配置 AIOps。

```bash
cd python
python -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements-core.txt
python -m venv .venv-holmes
.venv-holmes/bin/python -m pip install holmesgpt==0.49.0
curl -fLsS https://raw.githubusercontent.com/HolmesGPT/holmesgpt/0.49.0/server.py -o .venv-holmes/server.py
python integration/holmes_smoke.py
```

Windows PowerShell 可用以下命令。若上游依赖不支持本机平台，可在 WSL 中执行上面的命令。

```powershell
cd python
py -3.12 -m venv .venv
.venv\Scripts\python.exe -m pip install -r requirements-core.txt
py -3.12 -m venv .venv-holmes
.venv-holmes\Scripts\python.exe -m pip install holmesgpt==0.49.0
Invoke-WebRequest https://raw.githubusercontent.com/HolmesGPT/holmesgpt/0.49.0/server.py -OutFile .venv-holmes/server.py
.venv\Scripts\python.exe integration/holmes_smoke.py
```

[联调脚本](../python/integration/holmes_smoke.py) 也接受 `--python` 和 `--server` 指定独立解释器和官方入口路径。它在回环地址启动临时服务，不需要真实密钥。每轮测试都要经过以下过程。

1. 在网关和订单服务注入同一 Trace 的三次异常。两次网关异常去重，窗口关闭后共同提交给 HolmesGPT。单独的 API 用例通过 FastAPI TestClient 投递订单指标，等待后台定时器关窗。
2. 本地测试模型请求官方 `execute_prometheus_instant_query` 工具执行 `cpu_usage_percent{service="order-service"}`。本地 Prometheus 接口返回两个版本的样本。模型收到工具结果后才能返回带有调用 ID 和逐字引用的诊断。
3. 独立验证批准后恢复、拒绝和验证失败后回滚。API 用例还会重新启动应用生命周期，用同一 SQLite 检查点审批，再次审批应返回 409。

成功时出现 `HolmesGPT integration passed 4 PromQL queries`。这些用例验证调用链和处置分支。模型按脚本回答，不能由此估计根因定位准确率。

## 2. 连接实际模型与数据源

**HolmesGPT 端**　已有服务时，确认它支持工具调用、严格 JSON Schema 和返回工具结果。新建本地服务时，先完成第 1 节安装。下面从 `python/` 启动，仅启用 Prometheus 示例。先把 [配置样例](../python/integration/holmes-config.example.yaml) 中的地址改为受信任的只读 Prometheus 接口。请用有实际指标的服务，其标签需能对应项目拓扑中的服务名。往 AIOps 提交样本不会把数据写入 Prometheus。

```bash
export HOLMES_CONFIGPATH_DIR="$(mktemp -d)"
cp integration/holmes-config.example.yaml "$HOLMES_CONFIGPATH_DIR/config.yaml"
export ENABLED_BY_DEFAULT_TOOLSETS=""
read -rsp "OpenAI API key: " OPENAI_API_KEY
export OPENAI_API_KEY
read -rsp "Holmes service key: " HOLMES_API_KEY
export HOLMES_API_KEY
.venv-holmes/bin/python -m uvicorn server:app --app-dir .venv-holmes --host 127.0.0.1 --port 5050
```

使用强随机的服务密钥。将模型密钥仅提供给 HolmesGPT。其他模型由管理员在服务侧配置。对接其他主机时请使用受保护的 HTTPS 服务。为调查进程单独授予最小只读权限，禁用通用命令、写操作和无关工具。AIOps 不会代为批准 HolmesGPT 的工具请求。提示词本身不能限制工具权限。

**AIOps 端**　在另一个终端的 `python/` 中激活项目虚拟环境。参考 [配置样例](../python/.env.example) 在本地 `.env` 填入配置，已有文件时合并所需字段。不要将任何密钥提交到仓库。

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

`GET /` 中的 `holmes_configured` 只表示配置了地址。按 [README](../README.md) 提交指标，用 `GET /api/v1/incidents/{incident_id}` 查看调查状态、`rca.evidence` 和 `audit`。可在同一拓扑中加入未告警的依赖，观察它是否进入候选。接入真实模型可能产生费用，诊断服务及模型提供商会收到告警字段或调查数据。敏感日志应在源侧脱敏。AIOps 不存整段工具会话，但会保存告警、诊断和引用片段。查询 API 仅供可信环境使用。

## 3. 判断是否通过与排错

`collecting` 表示窗口未关闭，`investigating` 表示正在排查。调查完成后，模型只能建议一个白名单动作或 `none`。AIOps 核对成功工具调用、目标服务和原文。对于 Prometheus 查询，只校验返回的数据，排除模型生成的查询语句和说明。证据匹配不能单独证明因果关系。

| 观察到的值 | 建议检查 |
| --- | --- |
| `rca.metadata.reason = holmes_not_configured` | 检查服务基址和启动工作目录 |
| `holmes_http_401`、`holmes_unavailable`、`holmes_timeout` | 核对鉴权、服务可达性及模型响应耗时 |
| `invalid_response`、`invalid_diagnosis` | 检查所选模型是否支持严格结构化输出及动作枚举 |
| `missing_tool_evidence`、`unverified_tool_evidence`、`target_not_in_evidence` | 查看只读工具是否启用，核对调用 ID、成功状态、原文与完整服务名 |
| `inconclusive`、`low_confidence`、`out_of_scope_target`、`no_playbook` | 人工补查数据源、根因、拓扑或可用动作 |
| `rca.metadata.status = confirmed` 但事件为 `manual_review` | 查看自愈风险与影响范围，L2 需要人工处置 |

调查失败会留存原因并停止自动处置。正在调查的任务保存在内存，等待审批的计划持久化到 SQLite。升级后，旧版规则生成的待批计划缺少已核验证据，批准后将被标为 `stale`，不会执行。请用新事件重新调查。所有自愈执行仍在 SQLite 沙箱内。
