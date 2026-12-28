# 排障 Skill 的生成、自改进与渐进式披露

本页说明候选评审模式。如需通过 `skill_manage` 直接创建或修订本地技能，参阅[自动模式](auto-skills.md)。

项目最初有 [5 个自定义 Skill](../python/evaluation/skills_v1/)。本次实验用 8 组模拟告警生成候选，在独立进程回放后，新增 3 个 Skill，给原有 5 个各补充一项指标核验。当前[技能库](../python/skills/)有 8 个独立名称。内置的通用 Skill 和用于复现的旧版副本均不计入。

## 复现实验

在仓库根目录使用 Python 3.12。已安装依赖时省略 `--setup`。报告和导出目录可省略，指定时请使用新路径。

```bash
python run_three_agents.py --setup --evolve-skills --report replay.json --export-skills .skill-preview
git diff --no-index python/skills .skill-preview
```

第一条命令启动本地诊断进程，实际调用 `fetch_skill`、MCP 和 `SuggestSkills`。第二条命令核对实验导出与本次收录的版本。基线来自提交 [867cbf2](https://github.com/ZLloveZW/multi-agent-aiops-python/tree/867cbf27b6e3924eb0f9e76076902fe20f5692a1/python/skills)，后续修改正式技能不会改变实验输入。程序在临时目录构建候选，全部通过才导出，不会直接改写运行中的技能库。

[逐条报告](../python/evaluation/skill-replay.json)记录了改动类型、指标组合、正文变更前后的 SHA-256、按需读取和回放结果。新增按基线中不存在的名称统计，修订按同名文件内容变化统计，重复建议不累计。

| 改动 | 告警场景 | 增加的核验指标 | 帮助回答的问题 |
| --- | --- | --- | --- |
| 新增 | [队列积压](../python/skills/queue-depth/SKILL.md) | `worker_busy_percent` | 消费者忙不过来，还是有空闲资源却收不到任务？ |
| 新增 | [缓存未命中](../python/skills/cache-miss-percent/SKILL.md) | `backend_latency_ms` | 未命中增加时，回源延迟是否也升高？ |
| 新增 | [线程池饱和](../python/skills/thread-pool-usage-percent/SKILL.md) | `blocked_threads` | 线程繁忙是否伴随阻塞？ |
| 修订 | [CPU 饱和](../python/skills/cpu-saturation/SKILL.md) | `cpu_throttled_percent` | 容器是否触发 CPU 限流？ |
| 修订 | [内存泄漏](../python/skills/memory-leak/SKILL.md) | `post_gc_heap_percent` | 多次 GC 后的堆占用低点是否持续上升？ |
| 修订 | [连接池耗尽](../python/skills/connection-pool/SKILL.md) | `db_pool_waiters` | 连接占满时是否有请求排队？ |
| 修订 | [Pod 重启](../python/skills/pod-restarts/SKILL.md) | `failed_probe_count` | 重启时点是否与存活探针失败重合？ |
| 修订 | [版本回归](../python/skills/release-regression/SKILL.md) | `http_429_percent` | 新版本的错误率上升是否来自请求限流？ |

## 模型看到了什么

1. **渐进式披露**。上游运行时在提示词里展示名称和描述。模型匹配到告警后调用 `fetch_skill` 读取正文。新加的核验步骤只写进正文。回放检查初始提示词未泄露这些步骤，且实际取回了预期 Skill。
2. **提出经验**。开启候选收集后，[诊断客户端](../python/core/rca_client.py)在调查请求中声明 `SuggestSkills`，[本地诊断进程](../python/integration/native_engine.py)把它绑定到该轮执行器。该工具只收集建议。借鉴上游同名工具，项目使用约束更窄的参数格式。模型复盘工具调用，提交告警指标、辅助指标和待修订技能名。技能名为空意味着建议新增。检查项文案取自[受控模板](../python/core/skill_learning.py)，模型只选择关联关系。
3. **验证证据**。[根因分析 Agent](../python/agents/rca_agent.py)先核验诊断、引用、置信度及处置白名单。学习仅处理目标服务的高值告警。两项指标必须在建议之前由只读 MCP 成功查询，响应中有同服务、同指标的有限数值，且诊断引用了这两次调用。修订还要求实际读取过该 Skill。建议和技能正文均不能充当处置证据。
4. **去重和评审**。只保留白名单内的指标组合、技能标识和内容摘要。相同提案去重，拒绝未匹配的替换、正文已有的重复检查、基线变化、候选摘要不符和同批冲突。回放通过后仍需检查差异再提交。可以通过 Git 恢复旧版技能。

## 16 次回放能证明什么

[脚本模型](../python/evaluation/skill_replay.py)使用[合成数据](../python/evaluation/skill_scenarios.json)，由本地 HTTP 服务模拟 Prometheus。每个场景事先配置一个异常的辅助信号，脚本通过 MCP 查询并用预设阈值找到它。指标组合与检查文案的选择范围由开发者定义。实验不调用付费模型、不接入生产集群、不执行自愈动作。

- 发现阶段在 `order-service` 找出 8 个候选。脚本从工具响应选取异常指标，不直接读取场景中的预期技能名。
- 回放阶段关闭建议工具，用候选技能目录重启诊断服务。正例使用 `payment-service` 和另一组数值，8 次都按需读取技能并查询对应的辅助指标，走确认分支。
- 反例使用 `inventory-service`，保留主告警，辅助指标恢复正常。8 次都转入人工排查，未建议自动处置。

这些结果验证技能生成、更新、读取、取证与分支控制。场景是构造的，不能据此推算真实 LLM 的诊断准确率、学习能力或性能收益。另行导入的 307 个上游用例与本次回放单独统计。

## 从实际诊断收集后续候选

按[运行指南](diagnosis.md)配置模型和只读数据源。采集默认关闭，启用后模型可能多调用工具。只支持项目的 `aiops-observations` 工具集和[指标白名单](../python/integration/ops_mcp.py)，业务侧需提供实际可查的指标及 `service` 标签。

```bash
export AIOPS_SKILL_REVIEW_DIR="$PWD/.skill-review"
python run_three_agents.py --serve
```

新建议写入独立的 JSON 文件。可以将确定要检查的文件放入一个目录，按现有示例提供独立的合成回放场景后执行以下命令。

```bash
python run_three_agents.py --evolve-skills --candidates .skill-review --scenarios scenarios.json --report review.json --export-skills .skill-preview
git diff --no-index python/skills .skill-preview
```

每条场景的 `alert` 和 `signal` 应分别对应候选的 `trigger_metric` 和 `check_metric`。为 `readings`、`values` 各给出两个模拟读数，分别用于发现和正例回放。负例由脚本构造。已有候选模式跳过发现阶段，从当前技能库构建预览。缺少验证场景时拒绝导出。检查指标的业务含义、数据源权限、适用范围和反例，将认可的差异合入 `python/skills/`，重启服务后生效。候选目录只用于存放待评审 JSON。
