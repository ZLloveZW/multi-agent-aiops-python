# 根因分析配置与排查

网关先告警，订单服务随后出现 CPU 峰值。要确认故障来自哪个服务，可以先按下面的步骤复现一次排查，再换成自己的数据源。

## 1. 在本机复现一次排查

在仓库根目录使用 Python 3.12。首次运行需要联网安装依赖，已有完整环境可省略 `--setup`。从旧版升级后请先执行一次 `--setup`，将可编辑安装指向新的源码目录。脚本会创建 `python/.venv-rca`，原环境和审批数据库会保留。

```bash
python run_three_agents.py --setup
```

Windows 可用 `py -3.12`，Linux 和 macOS 可用 `python3.12`。[启动脚本](../run_three_agents.py)会创建或更新应用和诊断引擎各自的虚拟环境，优先使用 uv，没有 uv 时使用 pip。若本机不支持部分依赖，可在 WSL 中运行。

| 观察点 | 脚本应当验证的结果 |
| --- | --- |
| 告警聚合 | 同一 Trace 上的两次网关异常去重后，和订单服务异常合并成一个事件 |
| 只读取证 | 读取 CPU 排障指南，通过 MCP 获取指标、日志和部署版本，用 PromQL 对照 v3 的 95% 和 v2 的 41% |
| 处置 | 引用与目标通过核验后，分别演练批准、拒绝和验证失败后的回滚 |
| 恢复 | 重启应用后用同一检查点审批，再次审批返回 409 |

末尾看到 `Skills and MCP verified` 和 `RCA integration passed 4 PromQL queries` 表示联调通过。[联调脚本](../python/integration/rca_smoke.py)使用脚本模型、临时数据库和模拟数据源，无需真实密钥。它验证流程，不能衡量真实模型准确率。只想看预录结果可运行 `python run_three_agents.py --demo approve`。

## 2. 接入自己的模型与数据

将[配置样例](../python/integration/rca-config.example.yaml)复制到独立目录，修改模型标识和 `prometheus_url`。模型需要支持工具调用和严格 JSON Schema。若只使用 MCP，把整个 `toolsets` 段替换为 `toolsets: {}`。

启动前按[只读数据源配置](rca-evaluation.md)设置需要的 `OPS_PROMETHEUS_URL`、`OPS_LOKI_URL` 和 `OPS_CMDB_FILE`。只会注册已配置的数据源。指标标签、快照中的服务名和拓扑节点要一致。向本项目提交指标不会把数据写入 Prometheus。

配置目录通过启动终端的 `AIOPS_RCA_CONFIG_DIR` 指定。旧变量 `HOLMES_CONFIGPATH_DIR` 继续有效，同时设置时以前者为准。以下示例使用 Bash。模型密钥和审批口令在本机输入。切勿提交到仓库。

```bash
export AIOPS_RCA_CONFIG_DIR="$HOME/.config/aiops-rca"
mkdir -p -m 700 "$AIOPS_RCA_CONFIG_DIR"
cp -n python/integration/rca-config.example.yaml "$AIOPS_RCA_CONFIG_DIR/config.yaml"
# 按实际环境编辑 $AIOPS_RCA_CONFIG_DIR/config.yaml 后再继续
read -rsp "OpenAI API key: " OPENAI_API_KEY
export OPENAI_API_KEY
read -rsp "AIOps approval token: " AIOPS_APPROVAL_TOKEN
export AIOPS_APPROVAL_TOKEN
python run_three_agents.py --serve
```

Windows PowerShell 也可以使用 `$env:AIOPS_RCA_CONFIG_DIR` 指定配置目录，配置模型密钥和审批口令后运行 `py -3.12 run_three_agents.py --serve`。

打开 [API 文档](http://127.0.0.1:8000/docs)，按 [API 示例](api.md)提交指标。可用 `--port 8080` 更改 API 端口。按 Ctrl+C 停止服务。审批口令只用于本项目的 L1 审批。需要收集排障经验时再启用 [`--serve --auto-skills`](auto-skills.md)，常驻模式下的候选技能需要审阅与回放后才会生效。

**数据边界**　默认工具集已关闭，请只启用必要的只读工具，关闭命令执行和写操作。模型和数据源仍可能收到请求，外部推理可能产生费用。请在源侧脱敏。系统保存告警、诊断和证据片段，查询接口仅限可信环境使用。

## 3. 确认调用方式

访问 `GET /`，查看 `rca_transport`。它反映配置方式，不能证明模型可用。再查看 `GET /api/v1/incidents/{incident_id}` 中的 `rca.evidence` 和 `audit`，确认工具真正返回了可核验的证据。

| 返回值 | 含义 |
| --- | --- |
| `local` | 由启动脚本管理独立 Python 进程，直接执行仓库内的推理代码 |
| `http` | 单独启动应用并显式配置了[外部兼容服务](external-diagnosis.md) |
| `unconfigured` 或 `incomplete` | 诊断未配置或本机通道参数不完整，事件转人工 |

完整联调和 `--serve` 默认使用[本地推理入口](../python/integration/native_engine.py)。启动器校验源码位置，两个 Python 环境通过[带身份验证的本机通道](../python/integration/engine_channel.py)传递 JSON。Windows 使用命名管道，Unix 系统优先使用域套接字，禁用时使用回环地址的临时端口。诊断进程无需启动 HTTP 应用。即使配置过外部地址，本地调查失败也不会改发给外部服务。

## 4. 根据事件状态排查

`collecting` 表示窗口未关闭，`investigating` 表示正在排查。调查完成后，模型只能建议一个白名单动作或 `none`。AIOps 核对成功工具调用、目标服务和原文。对于 Prometheus 查询，只校验返回的数据，排除模型生成的查询语句和说明。证据匹配不能单独证明因果关系。

| 观察到的值 | 建议检查 |
| --- | --- |
| `rca.metadata.reason = holmes_not_configured` | 确认通过 `--serve` 启动，单独运行 API 时检查[外部服务配置](external-diagnosis.md) |
| `local_diagnosis_unavailable` | 检查诊断进程和本机通道，用启动脚本一起重启 API 和诊断进程 |
| `local_diagnosis_busy`、`holmes_timeout` | 检查并发、模型和工具耗时，默认并发为 3，单次超时为 90 秒 |
| `local_diagnosis_failed` | 查看诊断进程的错误类型，核对模型配置及数据源权限 |
| `response_too_large` | 缩小查询时间范围和工具返回量，诊断响应上限为 8 MiB |
| `invalid_response`、`invalid_diagnosis` | 检查所选模型是否支持严格结构化输出及动作枚举 |
| `missing_tool_evidence`、`unverified_tool_evidence`、`target_not_in_evidence` | 查看只读工具是否启用，核对调用 ID、成功状态、原文与完整服务名 |
| `inconclusive`、`low_confidence`、`out_of_scope_target`、`no_playbook` | 人工补查数据源、根因、拓扑或可用动作 |
| `rca.metadata.status = confirmed` 但事件为 `manual_review` | 查看自愈风险与影响范围，L2 需要人工处置 |

调查失败会留存原因并停止自动处置。正在调查的任务保存在内存，等待审批的计划持久化到 SQLite。升级后，旧版规则生成的待批计划缺少已核验证据，批准后将被标为 `stale`，不会执行。请用新事件重新调查。所有自愈执行仍在 SQLite 沙箱内。

[排障技能和评测](rca-evaluation.md) · [源码分工](architecture.md#源码分工) · [第三方组件与许可](../THIRD_PARTY_NOTICES.md)
