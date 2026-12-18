# 用 HolmesGPT 排查聚合告警

[HolmesGPT 源码](../third_party/holmesgpt/) 来自 [0.49.0](https://github.com/HolmesGPT/holmesgpt/tree/9b3654e2c05f10637bf9bb7cee6883762ed59b8d)。本仓库保留完整的 `holmes/` 包、服务入口、依赖元数据和[许可证](../third_party/holmesgpt/LICENSE)。上游将版本号在发布时写入软件包，因此直接从源码启动时日志可能显示开发版。模型推理和工具检索运行在独立进程，AIOps 通过 `POST /api/chat` 交付告警，核实结果后决定是否进入自愈。

## 1. 第一次运行

在仓库根目录使用 Python 3.12。以下两条命令按平台选一条执行。

```bash
# Linux 或 macOS
python3.12 run_three_agents.py --setup
```

```powershell
# Windows PowerShell
py -3.12 run_three_agents.py --setup
```

[启动脚本](../run_three_agents.py) 分别将 AIOps 核心依赖和仓库中的 HolmesGPT 源码安装到 `python/.venv`、`python/.venv-holmes`。两边依赖的 FastAPI 版本不同。安装时优先使用本机已有的 uv，否则使用 pip。首次安装需要访问 Python 包索引。已有同名环境时会更新相应依赖。Windows 若遇到上游依赖不支持本机平台，可在 WSL 下运行。

重跑联调只需执行 `python run_three_agents.py`。[服务启动器](../python/integration/holmes_runtime.py) 会检查实际导入的包路径。[联调脚本](../python/integration/holmes_smoke.py) 在回环地址启动临时模型、Prometheus 和 Loki 测试接口，另提供 CMDB 示例快照，不需要真实密钥。临时状态和数据库会在联调结束时清理。

1. 在网关和订单服务注入同一 Trace 的三次异常。两次网关异常去重，窗口关闭后共同提交给 HolmesGPT。单独的 API 用例通过 FastAPI TestClient 投递订单指标，等待后台定时器关窗。
2. 模型通过 `fetch_skill` 按需读取 CPU 排障指南，随后通过三个 MCP 工具获取指标、日志和版本，并调用官方 `execute_prometheus_instant_query` 工具执行 `cpu_usage_percent{service="order-service"}`。本地 Prometheus 接口返回两个版本的样本。模型收到工具结果后才能返回带有调用 ID 和逐字引用的诊断。
3. 独立验证批准后恢复、拒绝和验证失败后回滚。API 用例还会重新启动应用生命周期，用同一 SQLite 检查点审批，再次审批应返回 409。

成功时出现 `Skills and MCP verified` 和 `HolmesGPT integration passed 4 PromQL queries`。这些用例验证调用链和处置分支。模型按脚本回答，不能由此估计根因定位准确率。

使用 `python run_three_agents.py --setup --eval` 可独立验证原有五个技能和证据不足的转人工路径。详见[评测指南](rca-evaluation.md)。

## 2. 连接实际模型与数据源

默认诊断入口为 `/api/chat`。可选的 `--serve --auto-skills` 使用本项目的 `/api/skill-chat`，允许模型持久化本地技能。请先阅读[三级披露与自动写入](auto-skills.md)。

### 在本机同时运行三个 Agent

先完成第 1 节的安装。在仓库根目录创建单独的 HolmesGPT 配置目录，将[样例](../python/integration/holmes-config.example.yaml)复制为其中的 `config.yaml`。修改副本中的模型标识和 `prometheus_url`，确认数据源只允许读取，且指标标签能对应项目拓扑中的服务名。将监控样本提交给 AIOps 不会向 Prometheus 写入数据。

内置服务注册八个排障技能，按需读取正文。[技能更新与回放](skill-evolution.md)可单独验证。要启用项目 MCP 工具，在运行 `--serve` 前按[只读数据源配置](rca-evaluation.md)设置 `OPS_PROMETHEUS_URL`、`OPS_LOKI_URL` 和 `OPS_CMDB_FILE` 中需要的变量。未配置的数据源不会注册对应 MCP 工具。

以下示例使用 Bash。模型密钥和审批口令在本机输入。切勿提交到仓库。

```bash
export HOLMES_CONFIGPATH_DIR="$(mktemp -d)"
cp python/integration/holmes-config.example.yaml "$HOLMES_CONFIGPATH_DIR/config.yaml"
# 按实际环境编辑 $HOLMES_CONFIGPATH_DIR/config.yaml 后再继续
read -rsp "OpenAI API key: " OPENAI_API_KEY
export OPENAI_API_KEY
read -rsp "AIOps approval token: " AIOPS_APPROVAL_TOKEN
export AIOPS_APPROVAL_TOKEN
python run_three_agents.py --serve
```

Windows PowerShell 也可以使用 `$env:HOLMES_CONFIGPATH_DIR` 指定配置目录，配置模型密钥和审批口令后运行 `py -3.12 run_three_agents.py --serve`。

`--serve` 会给仓库内的 HolmesGPT 进程分配本机临时端口与随机服务密钥。AIOps 通过启动时的环境变量连接它，这次运行会覆盖已有的 `AIOPS_HOLMES_URL`、`AIOPS_HOLMES_API_KEY`，不会修改 `.env`。待审批的 L1 计划另需独立的 `AIOPS_APPROVAL_TOKEN`。打开 [API 文档](http://127.0.0.1:8000/docs)，按 [README](../README.md) 提交指标。可用 `--port 8080` 更改 API 端口。Ctrl+C 关闭两个进程。

启动时会禁用默认工具集。请只给配置文件中的工具授予最小只读权限。禁用通用命令、写操作和无关工具。AIOps 不代为批准 HolmesGPT 的工具请求。实际模型调用可能产生费用。

### 连接已部署的外部 HolmesGPT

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

`GET /` 中的 `holmes_configured` 只表示配置了地址。按 [README](../README.md) 提交指标，用 `GET /api/v1/incidents/{incident_id}` 查看调查状态、`rca.evidence` 和 `audit`。接入真实模型可能产生费用，诊断服务及模型提供商会收到告警字段或调查数据。敏感日志应在源侧脱敏。AIOps 不存整段工具会话，但会保存告警、诊断和引用片段。查询 API 仅供可信环境使用。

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
