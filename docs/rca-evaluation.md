# 根因分析的工具、排障指南和评测

## 跟踪一次排查

[诊断适配器](../python/agents/rca_agent.py) 将同一事件的告警、动态基线和候选服务交给[本地诊断进程](../python/integration/native_engine.py)。[上游多轮工具调用循环](../third_party/rca-engine/holmes/core/tool_calling_llm.py) 支持 ReAct 式排查。模型每轮可以请求一个或多个工具，根据返回的观测决定继续取证或输出诊断。线上调用顺序由模型决定。

以订单服务 CPU 升高为例，本地联调按以下顺序检查实际调用。

1. 模型先看到技能目录，通过 `fetch_skill` 读取 [cpu-saturation](../python/skills/cpu-saturation/SKILL.md) 正文。
2. 通过 MCP 查发布版本、CPU 和重试日志，同时用内置 PromQL 工具对照两个版本。模拟数据中 v3 的 CPU 为 95%，v2 为 41%，日志显示请求量稳定且 v3 出现重试循环。
3. 诊断进程返回结构化根因、目标、工具调用 ID、原文引用、置信度和建议动作。适配器逐条核对证据，检查服务范围、置信度和动作白名单。技能正文、任务清单、CMDB 快照均不能当作处置证据。引用核验只能确认出处，因果关系还需要结合具体观测判断。
4. 通过核验才交给自愈 Agent 制定计划。证据不足转人工。风险评估、预演、审批和回滚详见[架构说明](architecture.md)。

| 项目技能 | 关键判断 |
| --- | --- |
| [CPU 饱和](../python/skills/cpu-saturation/SKILL.md) | 流量增长、热点重试还是版本回归 |
| [内存泄漏](../python/skills/memory-leak/SKILL.md) | GC 后占用是否持续升高，是否伴随 OOM |
| [连接池耗尽](../python/skills/connection-pool/SKILL.md) | 客户端等待连接，还是数据库不可用 |
| [Pod 重启](../python/skills/pod-restarts/SKILL.md) | 区分发布替换、配置错误、探针和 OOM |
| [版本回归](../python/skills/release-regression/SKILL.md) | 同负载下新旧版本表现是否有差异 |
| [队列积压](../python/skills/queue-depth/SKILL.md) | 检查消费者忙碌程度和积压变化 |
| [缓存未命中](../python/skills/cache-miss-percent/SKILL.md) | 比较回源延迟和后端错误 |
| [线程池饱和](../python/skills/thread-pool-usage-percent/SKILL.md) | 检查线程阻塞和锁竞争 |

新增 3 个技能，原有 5 个各补充一项交叉核验。[生成、修订与正反例回放](skill-evolution.md)使用独立的合成场景。

## 给常驻服务接入只读数据源

按[启动指南](diagnosis.md)准备模型及审批口令。在启动 `--serve` 的终端配置下列环境变量。本地诊断进程注册八个自定义技能，并按已配置的数据源注册 [stdio MCP Server](../python/integration/ops_mcp.py)。仅配置一个数据源时，只会启用对应的 MCP 工具。独立部署的诊断服务 需自行注册技能和 MCP Server。

| 启动环境变量 | MCP 工具 | 数据约定 |
| --- | --- | --- |
| `OPS_PROMETHEUS_URL` | `ops_metric` | 请求 `/api/v1/query`，指标需有 `service` 标签。只接受代码中列出的指标名，按需配置 recording rules |
| `OPS_LOKI_URL` | `ops_logs` | 请求 `/loki/api/v1/query_range`，按 `service` 标签查近 1–60 分钟，最多 20 条 |
| `OPS_CMDB_FILE` | `ops_cmdb` | 读取运维方维护的 [JSON 导出文件](../python/integration/cmdb.example.json)，按服务名返回版本、环境和依赖。上限 1 MiB |

`OPS_PROMETHEUS_TOKEN` 和 `OPS_LOKI_TOKEN` 可选，需为对应数据源的只读 Bearer 令牌。请使用受信任的 HTTPS 服务，在数据源侧限制权限并清理敏感日志。工具会截断日志并遮盖部分常见密钥，无法识别所有敏感信息。CMDB 快照提供排查背景，不会自动改写服务拓扑。启动脚本从当前进程读取这些变量，不能只写入 AIOps 的 `python/.env`。

以下示例假设本机已有兼容数据源，应替换为自己的地址和快照。只需要 MCP 时，请将模型配置中整个 `toolsets` 段替换为 `toolsets: {}`。配置样例中另行启用的原生 PromQL 工具支持自由查询，MCP 的指标白名单仅对 `ops_metric` 生效。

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

第一条命令只评测诊断阶段。它启动本地诊断进程、MCP 和合成数据接口。[六个场景](../python/evaluation/cases.json) 覆盖五种故障和一例证据不足。脚本模型按预设场景请求技能、调用工具、给出建议。程序核验实际返回的工具结果、技能和处置分支，另用一对预设 A/B 响应验证[原生评分器](../third_party/rca-engine/tests/llm/utils/classifiers.py)的通过和失败路径。全程不需要 API 密钥。第二条命令单独验证从监控到沙箱自愈的批准、拒绝、验证失败回滚和重启续批。

### 对照组

```bash
python run_three_agents.py --setup --eval --compare --report comparison.json
```

该命令先加载项目的 8 个技能，再用空的项目技能目录启动独立进程，逐项运行同一批场景。内置工具和上游自带技能均保留。第一组保存在顶层，第二组保存在 `without_project_skills`。按结果的 `id` 配对。离线模式只验证两条调用路径，脚本模型会按组选择是否查阅技能，不能用来测量技能带来的准确率提升。

增加 `--live` 可用真实模型做两组诊断与评审，调用量和费用会增加。两组顺序固定，单轮结果可能受随机性、缓存和负载影响。请记录运行环境并多次重复后再解释差异。

### 可选的真实模型评测

在启动终端配置 `OPENAI_API_KEY` 后，以下命令会调用付费模型。可用 `AIOPS_EVAL_MODEL` 和 `CLASSIFIER_MODEL` 指定诊断和评审模型，均填写不含提供商前缀的 OpenAI 模型 ID。默认分别为 `gpt-4o` 和 `gpt-4.1`。工具继续读取合成数据，评测不会执行自愈。

```bash
python run_three_agents.py --eval --live --report rca-live.json
```

诊断模型只看到告警、拓扑、技能和所查数据。原生 `evaluate_correctness` 将模型返回的根因文本与预期要点逐项比较，全部覆盖才通过。建议动作和目标服务单独核对。真实模式将无有效诊断的场景保留在分母中，计为失败，评审模型不会收到系统兜底文案。六个合成场景仅适合做回归对照，不能直接推算生产准确率。

| 报告字段 | 含义 |
| --- | --- |
| `skill_hits` / `expected_routes` | 成功读取预期技能的案例数 / 目标和建议动作符合预期或正确转人工的案例数 |
| `mean_tool_calls` / `mean_latency_s` | 诊断阶段平均调用数（含技能和失败调用）及平均耗时，排除评审耗时 |
| `mean_model_tokens` | 仅在真实评测且每例均返回用量时计算，排除评分模型的用量 |
| `answered` / `end_to_end_pass_rate` | 有效回答数 / 同时通过文本评审与目标、动作核验的比例。仅评估诊断，不执行自愈 |
| `judge_pass_rate` | 真实评审模型判定通过的比例。离线模式中此字段和 Token 统计为 `null` |

报告仅保存汇总、工具名、技能 ID、状态和处置结果，不保存原始日志、参数和对话。

## 项目评测用例库

项目集成了 [上游原生评测套件](../third_party/rca-engine/tests/llm/)中的全部 307 个 `test_case.yaml`，沿用上游评分器及资源配置。[来源和版本](../third_party/rca-engine/)与项目场景分开记录。项目自建的 [6 个合成场景](../python/evaluation/cases.json)走三 Agent 系统中的 RCA 适配器，单独统计。原生套件直接测上游引擎，无法单独验证本项目新增的拓扑排序或处置策略。

| 类别 | 用例定义数 | 本地默认配置下 pytest 收集数 |
| --- | ---: | ---: |
| [问题调查与问答](../third_party/rca-engine/tests/llm/fixtures/test_ask_holmes/) | 294 | 317 |
| [上下文压缩](../third_party/rca-engine/tests/llm/fixtures/compaction/) | 7 | 7 |
| [健康检查](../third_party/rca-engine/tests/llm/fixtures/test_holmes_checks/) | 6 | 6 |
| 模型配置、前端工具文本恢复等 Python 测试 | — | 16 |
| **合计** | **307** | **346** |

一次用例定义可展开为多个参数组合。收集数表示 pytest 识别出的测试项，执行时仍可能因服务、模型或权限不可用而跳过。收集过程不计算通过率。

### 准备用例并验证测试发现

在项目根目录使用 Python 3.12 运行。已安装原生评测依赖时可省略 `--setup`。Windows 建议使用 WSL 或启用 Git 符号链接，以便共用工具配置。

```bash
python run_three_agents.py --setup --collect-evals
```

[准备程序](../python/evaluation/native_suite.py)按[校验清单](../python/evaluation/native-assets.json)从固定的[上游提交](https://github.com/HolmesGPT/holmesgpt/tree/9b3654e2c05f10637bf9bb7cee6883762ed59b8d/tests/llm/fixtures)获取 24 个仅在本地使用的附件，包括会话记录、测试凭据示例图及部分服务模拟配置。首次需要访问 raw.githubusercontent.com。每个文件通过 SHA-256 校验后才写入，已有文件若不匹配会停止，不会覆盖本地修改。这些附件已在根目录的 `.gitignore` 中列出，不要提交到版本库。其余 861 个文件及符号链接直接随仓库提供。

完成准备后，命令仅执行 `pytest --collect-only`，不调用付费模型、不创建集群资源。仓库根目录的 `pytest` 仍只运行本项目测试。可在 Linux 或 macOS 下单独运行上游离线文本恢复测试。

```bash
cd third_party/rca-engine
../../python/.venv-rca/bin/python -m pytest -o addopts= -q tests/llm/test_frontend_tool_turn_content.py
```

运行涉及集群的用例前，请检查对应的 `test_case.yaml`、工具权限和费用。部分用例会创建和删除 Kubernetes 命名空间、修改工作负载或访问外部服务。请使用隔离的临时测试环境，避免在生产集群上下文中直接执行整个套件。

## DeepSeek V4 Pro 公开评测参考

[2026 年 11 月 4 日上游报告](https://holmesgpt.dev/dev/development/evaluations/history/results_20261104_150441/)记录了 22 项快速测试，每项运行一轮。模型 `deepseek-v4-pro` 通过 19 项、失败 3 项、跳过或错误 0 项。[参考数据与用例 ID](../python/evaluation/deepseek-reference.json)单独维护，不会写入项目运行结果。

| 公开测试通过率 | 平均测试耗时 | P95 耗时 | 平均每项成本 |
| ---: | ---: | ---: | ---: |
| 86%（19/22） | 55.6 秒 | 116.4 秒 | 0.04 美元 |

22 项中包括日志分析、资源计数和技能建议等任务。以上数字仅描述该次公开快速评测，不能推导出 307 个场景的整体表现、本项目的根因定位准确率或知识图谱带来的提升。
