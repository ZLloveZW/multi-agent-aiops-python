# 根因分析的工具、排障指南和评测

## 跟踪一次排查

[诊断适配器](../python/agents/rca_agent.py) 将同一事件的告警、动态基线和候选服务交给 HolmesGPT。[上游多轮工具调用循环](../third_party/holmesgpt/holmes/core/tool_calling_llm.py) 支持 ReAct 式排查。模型每轮可以请求一个或多个工具，根据返回的观测决定继续取证或输出诊断。线上调用顺序由模型决定。

以订单服务 CPU 升高为例，本地联调按以下顺序检查实际调用。

1. 模型先看到技能目录，通过 `fetch_skill` 读取 [cpu-saturation](../python/skills/cpu-saturation/SKILL.md) 正文。
2. 通过 MCP 查发布版本、CPU 和重试日志，同时用内置 PromQL 工具对照两个版本。模拟数据中 v3 的 CPU 为 95%，v2 为 41%，日志显示请求量稳定且 v3 出现重试循环。
3. HolmesGPT 返回结构化根因、目标、工具调用 ID、原文引用、置信度和建议动作。适配器逐条核对证据，检查服务范围、置信度和动作白名单。技能正文、任务清单、CMDB 快照均不能当作处置证据。引用核验只能确认出处，因果关系还需要结合具体观测判断。
4. 通过核验才交给自愈 Agent 制定计划。证据不足转人工。风险评估、预演、审批和回滚详见[架构说明](architecture.md)。

| 项目技能 | 关键判断 |
| --- | --- |
| [CPU 饱和](../python/skills/cpu-saturation/SKILL.md) | 流量增长、热点重试还是版本回归 |
| [内存泄漏](../python/skills/memory-leak/SKILL.md) | GC 后占用是否持续升高，是否伴随 OOM |
| [连接池耗尽](../python/skills/connection-pool/SKILL.md) | 客户端等待连接，还是数据库不可用 |
| [Pod 重启](../python/skills/pod-restarts/SKILL.md) | 区分发布替换、配置错误、探针和 OOM |
| [版本回归](../python/skills/release-regression/SKILL.md) | 同负载下新旧版本表现是否有差异 |

## 给常驻服务接入只读数据源

按[启动指南](holmesgpt.md)准备模型及审批口令。在启动 `--serve` 的终端配置下列环境变量。内置服务自动加载五个技能，并按已配置的数据源注册 [stdio MCP Server](../python/integration/ops_mcp.py)。仅配置一个数据源时，只会启用对应的 MCP 工具。外部独立部署的 HolmesGPT 需自行注册技能和 MCP Server。

| 启动环境变量 | MCP 工具 | 数据约定 |
| --- | --- | --- |
| `OPS_PROMETHEUS_URL` | `ops_metric` | 请求 `/api/v1/query`，指标需有 `service` 标签。只接受代码中七个预定义指标名，按需配置 recording rules |
| `OPS_LOKI_URL` | `ops_logs` | 请求 `/loki/api/v1/query_range`，按 `service` 标签查近 1–60 分钟，最多 20 条 |
| `OPS_CMDB_FILE` | `ops_cmdb` | 读取运维方维护的 [JSON 导出文件](../python/integration/cmdb.example.json)，按服务名返回版本、环境和依赖。上限 1 MiB |

`OPS_PROMETHEUS_TOKEN` 和 `OPS_LOKI_TOKEN` 可选，需为对应数据源的只读 Bearer 令牌。请使用受信任的 HTTPS 服务，在数据源侧限制权限并清理敏感日志。工具会截断日志并遮盖部分常见密钥，无法识别所有敏感信息。CMDB 快照提供排查背景，不会自动改写服务拓扑。启动脚本从当前进程读取这些变量，不能只写入 AIOps 的 `python/.env`。

以下示例假设本机已有兼容数据源，应替换为自己的地址和快照。只需要 MCP 时，请将 HolmesGPT 配置中整个 `toolsets` 段替换为 `toolsets: {}`。配置样例中另行启用的原生 PromQL 工具支持自由查询，MCP 的指标白名单仅对 `ops_metric` 生效。

```bash
export OPS_PROMETHEUS_URL=http://127.0.0.1:9090
export OPS_LOKI_URL=http://127.0.0.1:3100
export OPS_CMDB_FILE="$PWD/python/integration/cmdb.example.json"
python run_three_agents.py --serve
```

## 复现项目评测

在仓库根目录用 Python 3.12 运行。首次加 `--setup` 安装两个环境及独立评测依赖。报告路径可省略，指定时需要一个尚不存在的 JSON 文件。

```bash
python run_three_agents.py --setup --eval --report rca-local.json
python run_three_agents.py
```

第一条命令只评测诊断阶段。它启动本地 HolmesGPT、MCP 和合成数据接口。[六个场景](../python/evaluation/cases.json) 覆盖五种故障和一例证据不足。脚本模型按预设场景请求技能、调用工具、给出建议。程序核验实际返回的工具结果、技能和处置分支，另用一对预设 A/B 响应验证[原生评分器](../third_party/holmesgpt/tests/llm/utils/classifiers.py)的通过和失败路径。全程不需要 API 密钥。第二条命令单独验证从监控到沙箱自愈的批准、拒绝、验证失败回滚和重启续批。

### 可选的真实模型评测

在启动终端配置 `OPENAI_API_KEY` 后，以下命令会调用付费模型。可用 `AIOPS_EVAL_MODEL` 和 `CLASSIFIER_MODEL` 指定诊断和评审模型，均填写不含提供商前缀的 OpenAI 模型 ID。默认分别为 `gpt-4o` 和 `gpt-4.1`。工具继续读取合成数据，评测不会执行自愈。

```bash
python run_three_agents.py --eval --live --report rca-live.json
```

诊断模型只看到告警、拓扑、技能和所查数据。原生 `evaluate_correctness` 将模型返回的根因文本与预期要点逐项比较，全部覆盖才通过。建议动作和目标服务单独核对。无有效诊断时停止评分，避免给系统兜底文案打分。六个合成场景仅适合做回归对照，不能直接推算生产准确率。

| 报告字段 | 含义 |
| --- | --- |
| `skill_hits` / `expected_routes` | 成功读取预期技能的案例数 / 目标和建议动作符合预期或正确转人工的案例数 |
| `mean_tool_calls` / `mean_latency_s` | 诊断阶段平均调用数（含技能和失败调用）及平均耗时，排除评审耗时 |
| `mean_model_tokens` | 仅在真实评测且每例均返回用量时计算，排除评分模型的用量 |
| `judge_pass_rate` | 真实评审模型判定通过的比例。离线模式中此字段和 Token 统计为 `null` |

报告仅保存汇总、工具名、技能 ID、状态和处置结果，不保存原始日志、参数和对话。

## HolmesGPT 原生评测

[上游评测目录](../third_party/holmesgpt/tests/llm/)保留 0.49.0 的评测代码、评分器、报告工具和选取的样本，包括 8 个排障场景、6 个上下文压缩场景和 6 个检查场景。[完整上游数据集](https://github.com/HolmesGPT/holmesgpt/tree/9b3654e2c05f10637bf9bb7cee6883762ed59b8d/tests/llm/fixtures)可按需另行获取。项目的六个合成场景独立维护。

仓库根目录执行 `pytest` 默认只运行项目测试。以下命令在完成 `--setup --eval` 后列出上游用例，随后只执行无需集群的文本恢复测试。

```bash
cd third_party/holmesgpt
../../python/.venv-holmes/bin/python -m pytest -o addopts= --collect-only -q tests/llm
../../python/.venv-holmes/bin/python -m pytest -o addopts= -q tests/llm/test_frontend_tool_turn_content.py
```

不要在生产集群上下文中直接运行整个上游套件。部分用例会执行 Kubernetes 创建、端口转发、清理命令或访问模型服务。若要运行这些用例，请先检查相应的 `test_case.yaml`，使用专用临时集群并确认模型费用。
