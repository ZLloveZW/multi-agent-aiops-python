# 本机控制台与容器部署

默认沙箱只操作本机的 SQLite 数据库。示例中的告警和诊断来自回放，界面会显示“演示回放”。查询接口没有用户鉴权，保持本机端口绑定，不要发布到公网。

## 用 Docker Compose 打开控制台

在仓库根目录执行以下命令，需要 Docker 和 Compose v2。

```bash
docker compose -f python/docker-compose.yml up --build -d
```

打开[事件中心](http://127.0.0.1:8000/console/)，在“诊断证据”核对服务和引用，在“调查过程”查看模型投票、候选服务覆盖数、工具调用结果和风险因子。切换到“服务拓扑”可以查看直接上游和下游。“处置记录”包含预演、审批和验证结果。页面只展示系统记录的步骤和证据。

基础组合启动应用和 [Prometheus](http://127.0.0.1:9090/targets)。第一次启动会在新数据库中生成一条待审批的订单故障。重启会保留原记录。默认没有审批口令，浏览器仅可查看。需要演练审批时，在 Bash 中执行以下命令。

```bash
read -rsp "Approval token: " AIOPS_APPROVAL_TOKEN
export AIOPS_APPROVAL_TOKEN
docker compose -f python/docker-compose.yml up -d app
```

在“待审批”选择方案，检查变更目标、版本和影响范围，再输入理由及同一口令。页面不会保存口令。拒绝后不会执行变更。批准后默认仅校验沙箱资源回读，额外业务验证见[健康探针](operations.md)。已处理的计划无法重复审批。

停止应用可运行 `docker compose -f python/docker-compose.yml down`。保留命名卷以便下次恢复。需要重新演练可在停止原实例后用新的 Compose 项目名（如 `-p aiops2`）启动，避免覆盖旧数据。

## 无 Docker 的本地演示

在仓库根目录完成 `python run_three_agents.py --setup --demo approve`，再从同一目录启动单个 worker。

```bash
export AIOPS_SEED_DEMO=true
export AIOPS_STATE_DB="$PWD/console-demo.sqlite"
read -rsp "Approval token: " AIOPS_APPROVAL_TOKEN
export AIOPS_APPROVAL_TOKEN
python/.venv/bin/python -m uvicorn api.main:app --app-dir python --host 127.0.0.1 --port 8000
```

Windows PowerShell 可以设置 `$env:AIOPS_SEED_DEMO="true"` 和 `$env:AIOPS_STATE_DB="console-demo.sqlite"`，再用 `python\.venv\Scripts\python.exe` 替换命令中的解释器。审批口令需单独设置。

预置事件仅在数据库文件不存在时生成。后续 API 请求不会套用预录答案。连接模型、外部拓扑、业务探针或定时采集前，请关闭 `AIOPS_SEED_DEMO` 并切换数据库。程序拒绝同时启用回放和外部集成。

## 接入业务指标

`GET /metrics` 让 Prometheus 观察本应用。反方向的定时采集默认关闭。以下示例让应用向 Prometheus 查询业务指标并交给监控 Agent，无需执行器密钥。在仓库根目录的 Bash 终端运行。

```bash
export AIOPS_SEED_DEMO=false
export AIOPS_PROMETHEUS_URL=http://prometheus:9090
export AIOPS_PROMETHEUS_METRICS='["up"]'
export AIOPS_MONITOR_CHECK_INTERVAL=30
docker compose -p monitoring -f python/docker-compose.yml up -d --build
```

启动另一个项目名前请先停止占用同一端口的实例。内置 Prometheus 仅采集平台自身及 Prometheus，示例 `up` 用于验证连通性。若使用业务指标，请替换 URL 和指标名，例如 `["cpu_usage_percent","error_rate"]`，并在源端添加 `service` 标签。容器中的 `localhost` 指向容器自身。需要 Bearer 认证时由环境变量 `AIOPS_PROMETHEUS_TOKEN` 提供口令。

- 允许 1 到 300 秒的采集间隔，每轮最多 20 个合法指标名。查询使用两倍间隔的范围选择器，例如 `cpu_usage_percent{service!=""}[60s]`。间隔建议至少等于抓取周期。
- 每个查询最多接收 1 MiB、200 条时间序列和 2,000 个样本。只保留允许的标签。投影后无法区分的多条时序会被跳过并计为查询错误，应在数据源端统一聚合。
- 使用原始采样时间按序输入，重复时间戳不重复计数。异常检测先积累 20 个点，窗口仍以接收时间计算。采集游标与窗口均为进程内状态。应用重启后可能重新读入最近的样本。
- `OPS_PROMETHEUS_URL` 供排障工具按需取证。持续采集使用独立的 `AIOPS_PROMETHEUS_URL` 配置，可与本地推理同时启用。

在 [Prometheus](http://127.0.0.1:9090/) 中分别查询以下指标。

| 查询 | 说明 |
| --- | --- |
| `up{job="aiops-agents"}` | 值为 1 表示 Prometheus 能抓取应用 |
| `aiops_prometheus_samples_total{result="accepted"}` | 已接收的定时采集样本数；另有 duplicate 和 invalid |
| `aiops_agent_processed_total`、`aiops_agent_errors_total` | 按 Agent 统计的完成和异常次数 |
| `aiops_agent_mean_latency_seconds` | 完成调用的平均耗时 |
| `aiops_baselines`、`aiops_collecting`、`aiops_investigating` | 内存时序数、开放窗口数和正在调查的事件数 |
| `aiops_integration_errors_total`、`aiops_last_success_timestamp_seconds` | 采集、拓扑刷新、Neo4j 同步的错误次数与最近成功时间，未成功过时为 0 |

## 运行完整诊断引擎

完整镜像会额外安装仓库内的第三方推理库。请按[模型配置指南](diagnosis.md)评估费用与数据范围。以下命令在仓库根目录运行。已设置的采集变量会继续生效。

```bash
read -rsp "Model API key: " OPENAI_API_KEY
export OPENAI_API_KEY
docker compose -f python/docker-compose.yml -f python/compose.rca.yml up -d --build
```

默认 [config/diagnosis.yml](../python/config/diagnosis.yml) 使用 OpenAI 模型，按需注册 MCP 数据源。可用 `AIOPS_CONFIG_FILE` 指向宿主机的配置文件绝对路径，文件须能由容器内 UID 10001 读取。密钥请放在环境变量中。该组合关闭回放，状态保存在 `/data/live.sqlite`。可以设置 `OPS_LOKI_URL`、`OPS_PROMETHEUS_URL` 及各自的访问令牌。

## 发布拓扑到 Neo4j

```bash
read -rsp "Neo4j password: " AIOPS_NEO4J_PASSWORD
export AIOPS_NEO4J_PASSWORD
docker compose --profile graph -f python/docker-compose.yml -f python/compose.topology.yml up -d --build
```

使用独立的本地密码，首次启动请等待数据库就绪和下一次拓扑刷新。组合默认挂载[演示 CMDB](../python/integration/cmdb.example.json)，状态保存在 `/data/topology.sqlite`。可以用 `AIOPS_CMDB_SOURCE` 指定本地 CMDB 文件绝对路径。启用完整诊断时，在上述两个文件之间增加 `-f python/compose.rca.yml`。导出规则和验证查询见[拓扑镜像](operations.md#发布隔离的拓扑副本)。

原有 Kafka 和 Grafana 可分别用 `--profile kafka` 或 `--profile grafana` 选用。启动 Grafana 前请设置 `GRAFANA_ADMIN_PASSWORD`。启用这些容器不会自动切换应用的事件总线。停止包含附加服务的组合时，请使用相同的配置文件和 profile。

## 本地验证

从根目录执行 `python/.venv/bin/python -m pytest -q`。若需检查浏览器交互，先在单独的测试环境安装 Playwright 和 Chromium，再运行 `python scripts/check_console.py`。脚本用两个临时数据库分别检查批准与拒绝。容器检查脚本仅由 CI 在临时 Compose 环境中执行。
