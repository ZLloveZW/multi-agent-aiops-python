# AIOps · Python 三 Agent 实验项目

监控 Agent 聚合告警，**HolmesGPT** 调用只读工具排查根因，故障自愈 Agent 用 LangGraph 处理风险评估、审批、执行和回滚。三个阶段共用同一份服务拓扑。

## 从源码运行三个 Agent

在仓库根目录使用 Python 3.12。首次运行会在 `python/` 下创建两个虚拟环境，安装依赖并启动本地联调。已有同名环境时会更新其中的依赖。首次安装需要访问 Python 包索引。

```bash
python run_three_agents.py --setup
```

再次运行用 `python run_three_agents.py`。看到 `HolmesGPT source loaded from` 和仓库中的 `third_party/holmesgpt` 路径，说明进程加载了内置源码。最后一行 `HolmesGPT integration passed 4 PromQL queries` 表示四条路径都通过了验证。

- **联调** 使用脚本模型、模拟 Prometheus 和 Loki 接口及 CMDB 快照。HolmesGPT 实际加载技能、通过 MCP 取证并运行内置 PromQL 工具。随后验证证据核验、LangGraph 审批和 SQLite 沙箱执行。
- **常驻 API** 按[配置指南](docs/holmesgpt.md)准备模型和只读数据源后，运行 `python run_three_agents.py --serve`。这会同时启动本地根因分析服务和 AIOps API。诊断失败或证据不足会转人工。
- **执行范围** 为本地模拟资源。两个模式均不写入 Kubernetes。监控窗口和动态基线驻留内存，待审批计划持久化到 SQLite。

## 排障技能的渐进式披露和自进化

项目提供两种方式。自动模式按名称与描述、正文、支撑文件三级披露，允许 Agent 在回答前把新 Skill 或正文修订保存到独立目录，新版本从下一次调查生效。运行以下离线演示可同时验证创建、模糊修订和会话隔离。接入真实服务时使用 `--serve --auto-skills`。详见[运行方式与边界](docs/auto-skills.md)和[回放报告](python/evaluation/auto-skill-replay.json)。

```bash
python run_three_agents.py --setup --skill-demo
```

候选评审模式从已核验的 MCP 调用中提取指标组合，提出新增或修订建议。独立回放和评审后再合入技能库。两种方式使用同一组模拟故障，结果不重复计数。

```bash
python run_three_agents.py --setup --evolve-skills
```

从 5 个原始技能出发，8 组模拟故障新增 3 个技能、修订 5 个，最终得到 8 个自定义技能。脚本模型在另一服务上完成 8 次正例回放，另有 8 次缺少辅助证据的反例转人工。实验只验证调用流程。[查看复现步骤](docs/skill-evolution.md) · [逐条回放记录](python/evaluation/skill-replay.json)

## 单独评测根因分析

在仓库根目录执行以下命令。首次安装后可省略 `--setup`。报告文件名每次需不同，省略 `--report` 时只输出终端结果。

```bash
python run_three_agents.py --setup --eval --report rca-local.json
```

六个合成场景覆盖 CPU 饱和、内存泄漏、连接池耗尽、Pod 重启、版本回归和证据不足。默认使用脚本模型验证技能选取、MCP 调用、处置分支和评分接口，无需密钥。真实模型评测需显式开启 `--live`，可能产生费用。见[数据源配置、指标口径和原生评测说明](docs/rca-evaluation.md)。

另有 [307 个上游运维评测用例](third_party/holmesgpt/tests/llm/fixtures/)，覆盖 294 个调查与问答场景、7 个上下文压缩场景和 6 个健康检查场景。以下命令准备经校验的本地附件，并列出可发现的测试项，不会执行故障注入或调用付费模型。详见[用例清单与 DeepSeek 公开基线](docs/rca-evaluation.md)。

```bash
python run_three_agents.py --setup --collect-evals
```

## 源码分工

| 工作 | 代码位置 |
| --- | --- |
| 监控投票、告警指纹、时间窗口和调用链聚合 | [监控 Agent](python/agents/monitor_agent.py) |
| 读取整组告警、拓扑 BFS 找出未告警的下游依赖、核验每条工具引用 | [诊断适配器](python/agents/rca_agent.py) 与 [HTTP 协议](python/core/holmes.py) |
| ReAct 式多轮调查与内置 Prometheus 工具 | [HolmesGPT 0.49.0 运行时](third_party/holmesgpt/) · [上游版本](https://github.com/HolmesGPT/holmesgpt/tree/9b3654e2c05f10637bf9bb7cee6883762ed59b8d) · [Apache-2.0](third_party/holmesgpt/LICENSE) |
| 只读 MCP 工具及八个排障技能 | [MCP Server](python/integration/ops_mcp.py) · [Skills](python/skills/) · [加载入口](python/integration/holmes_runtime.py) |
| 诊断评测、LLM-as-a-Judge 与报告 | [项目场景及评测入口](python/evaluation/) · [HolmesGPT 原生评测框架和完整用例库](third_party/holmesgpt/tests/llm/) |
| 根据核验结果制定 Playbook、评估风险、等待审批、执行与回滚 | [自愈 Agent](python/agents/heal_agent.py) 与 [沙箱](python/core/remediation.py) |

## 轻量离线回放

在 Python 3.12 虚拟环境中运行以下命令。默认 CLI 演示使用构造的 HTTP 响应，不需要密钥。它验证聚合和处置逻辑，跳过了实际的模型推理与外部工具查询。

```bash
cd python
python -m pip install -r requirements-core.txt
python demo.py approve
python demo.py reject
python demo.py rollback
python -m pytest -q
```

每次演示使用独立的临时数据库。程序为网关与订单服务分别建立基线，注入同一 Trace 的三次异常，推进测试时钟关闭窗口，然后关闭并重建编排器。命令行参数用于模拟审批选择与修复后的测量结果。

| 命令参数 | 操作 | 最终状态 | 沙箱版本 |
| --- | --- | --- | --- |
| `approve` | 批准版本变更，CPU 回放恢复正常 | `resolved` | 2 |
| `reject` | 拒绝，未执行 | `rejected` | 3 |
| `rollback` | 批准后 CPU 仍异常，撤销该次变更 | `rolled_back` | 3 |

## 本地 API 与人工审批

使用 `--serve` 时，在启动前配置 `AIOPS_APPROVAL_TOKEN`，然后直接使用下方客户端。若已有外部 HolmesGPT 服务，在 `python/.env` 配置 `AIOPS_HOLMES_URL` 和所需的 `AIOPS_HOLMES_API_KEY`，用以下命令在 `python/` 下单独启动一个 AIOps worker。审批口令独立设置。建议只绑定回环地址，保持 SQLite 路径固定，重启后才能读取同一个检查点。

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
- API 默认只做沙箱资源回读校验。`demo.py` 额外使用合成的 CPU 样本验证效果。两者都不能证明真实业务恢复。

### 提交连续指标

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

监控端默认用首发后 60 秒收集告警。相同指纹在 300 秒内静默，重复运行时请使用新的 Trace ID。可以用 `AIOPS_AGGREGATION_SECONDS` 和 `AIOPS_DEDUP_SECONDS` 调整。单次检测可用 `POST /api/v1/anomaly/detect`，传入 `values` 和 `current_value`。

## 代码与边界

| 模块 | 入口 |
| --- | --- |
| 动态基线与投票 | [time_series.py](python/models/time_series.py) |
| 告警指纹及窗口 | [monitor_agent.py](python/agents/monitor_agent.py) |
| 拓扑、诊断范围与证据校验 | [knowledge_graph.py](python/core/knowledge_graph.py) 和 [rca_agent.py](python/agents/rca_agent.py) |
| HolmesGPT HTTP 协议与联调 | [holmes.py](python/core/holmes.py) 和 [holmes_smoke.py](python/integration/holmes_smoke.py) |
| Playbook 和风险策略 | [heal_policy.py](python/agents/heal_policy.py) |
| 审批与断点恢复 | [heal_agent.py](python/agents/heal_agent.py) |
| 执行、熔断与回滚 | [remediation.py](python/core/remediation.py) |
| 自动测试 | [tests](python/tests) |

[架构与决策规则](docs/architecture.md) 说明拓扑、阈值、持久化范围和故障分支。[代码走读](docs/tutorial/03-agent-design.md) 给出复现路径。其余旧版教程和面试材料保留作历史参考，其中的四 Agent 设计、跨语言示例与性能数字不代表当前实现。原版入口见 [改造前的 README](https://github.com/NuistWang/multi-agent-aiops-python/blob/c4fec053814932188e3379da8f05201a3b8d725d/README.md)。
