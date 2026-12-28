# 排障技能的自主创建、渐进式披露和即时修订

## 复现

在仓库根目录使用 Python 3.12。已安装依赖可省略 `--setup`。可选的报告文件需要使用新名称。

```bash
python run_three_agents.py --setup --skill-demo --report auto-replay.json
```

[自动模式实验](../python/evaluation/skill_demo.py)从 [5 个旧版技能](../python/evaluation/skills_v1/)开始，启动本机 HolmesGPT 和 MCP 服务，使用脚本模型和[模拟指标](../python/evaluation/skill_scenarios.json)。它实际调用工具，在临时目录写入文件，并在同一个服务进程中启动后续调查。演示不会修改仓库，也不调用付费模型。

| 实验步骤 | 验证内容 |
| --- | --- |
| 8 组模拟故障 | 从只读 MCP 返回的指标中选取辅助信号，借助预设文案创建 3 个技能、修订 5 个 |
| CPU 排查 | 初始提示词只有目录，读取正文后再单独读取指标文档，未请求的模板保持未披露 |
| CPU 修订 | 故意把一个复数单词写成单数，检查模糊匹配能否修正原段落 |
| 5 个原有技能 | 修订成功后在同一调查重新读取，检查正文仍是旧版本 |
| 8 次正例回放 | 换服务和读数，重新按需读取技能，验证只查询主指标和对应的核验指标 |
| 8 次反例回放 | 换服务且去掉辅助异常，检查诊断转人工、没有自愈建议、没有额外写入 |

[自动模式报告](../python/evaluation/auto-skill-replay.json)记录每个文件的摘要和回放分支。场景与[候选评审模式](skill-evolution.md)共用，两份报告的数量不能相加。项目维护 8 个自定义技能。脚本模型控制工具选择和修订文案，实验只验证协议、持久化和分支行为。尚未评测真实模型能否恰当地触发学习、改善诊断准确率或降低成本。

## 用本地模型服务接入真实诊断

按[配置指南](holmesgpt.md)准备模型和只读数据源，使用独立的 `HOLMES_CONFIGPATH_DIR`。在仓库根目录运行以下命令。

```bash
python run_three_agents.py --serve --auto-skills
```

该开关在本地 HolmesGPT 进程启用受 API 密钥保护的 `/api/skill-chat`，同时切换 AIOps 的诊断客户端。原始 `/api/chat` 保持可用。项目没有修改上游源码。自动模式使用请求独立的工具列表，只开放排障技能、任务清单、三个只读 MCP 工具和已配置的 Prometheus 即时与区间查询工具。工具名与返回的引用都经过诊断适配器检查，技能和文件不能成为自愈依据。

### 审阅、发布与撤回

常驻服务将新建和修订的技能写入私有目录下的 `learned-skills/reviews.sqlite`。候选内容不会进入下一次诊断，模型也没有发布权限。调查失败时候选可以留存供审查。演示命令 `--skill-demo` 在临时目录中直接生效，用于验证多轮读取。两种模式都不会改写仓库中的原始技能。

使用与服务一致的配置目录和 Python 环境。在仓库的 `python/` 目录中运行以下命令，Windows 使用 `.venv\Scripts\python.exe`。将 `REVISION_ID` 替换成第一条命令列出的完整摘要。

```bash
.venv/bin/python -m evaluation.review_skill list
.venv/bin/python -m evaluation.review_skill diff REVISION_ID
.venv/bin/python -m evaluation.review_skill publish REVISION_ID
.venv/bin/python -m evaluation.review_skill rollback REVISION_ID
```

前两条命令用于检查候选和差异。审查通过后再运行第三条，只有需要撤回时才运行最后一条。发布命令会在独立的临时环境加载候选，用脚本模型、只读 MCP 和[已登记的场景](../python/evaluation/skill_scenarios.json)各回放一次正例和反例。要求正例命中技能并确认诊断，反例缺少辅助信号时转人工。未匹配已支持的指标组合、工具调用不符、当前版本变化都会阻止发布。

回放解析正文中的 `## Cross-check for high <主指标>` 和下一段的 `Query ops_metric for <辅助指标> `。它验证特定格式的调查步骤，不评估整份自由文本的正确性。请同时人工审阅。版本记录包含原文，需要限制目录访问权限。停用 `--auto-skills` 可只使用随仓库提供的技能。普通 `--serve` 另外支持[结构化候选评审](skill-evolution.md)。

## 三个层级

| 层级 | 模型获得的信息 | 入口 |
| --- | --- | --- |
| Tier 0 | 本地 Skill 的名称和描述 | 每次调查开始时构建系统提示词 |
| Tier 1 | 选中的完整 SKILL.md 和可用支撑文件名 | `skill_view(name="cpu-saturation")` |
| Tier 2 | 单个支撑文件的文本 | `skill_view(name="cpu-saturation", resource="references/metrics.md")` |

渐进式披露限定进入模型上下文的内容。运行时可以提前解析文件并缓存。只有先打开正文，才可读取项目随附的 [指标说明](../python/skills/cpu-saturation/references/metrics.md)或[对照模板](../python/skills/cpu-saturation/templates/comparison.md)。工具只开放 references、templates、assets 目录下的单层白名单文本文件，拒绝符号链接，不会执行脚本。

### 初始技能文本的 Token 统计

按 `o200k_base` 离线编码，8 份项目自定义 SKILL.md 以换行拼接共 1,602 tokens。同一批技能的实际 Tier 0 索引共 166 tokens，平均每个约 20.8 tokens。相对于假设初始提示词包含全部 8 份文件，技能文本减少 1,436 tokens，约 89.6%。这项对照不包含固定系统指令、内置技能、工具定义、历史对话、后续按需载入的正文及支撑文件，无法推算整次诊断的成本或时延。

在仓库根目录使用已安装的 Holmes 环境复核，使用 LiteLLM 本地附带的词表。

```bash
cd python
.venv-holmes/bin/python -m evaluation.skill_tokens
```

## 创建与自改进

[系统提示词与工具](../python/integration/skill_tools.py)引导模型完成至少 5 次工具调用的复杂调查、解决疑难问题或发现可复用流程后，判断经验是否新颖、可靠、值得保存。三个条件满足其一即可触发反思。达到 5 次没有强制写入。若发现已读取的技能缺步骤、命令有误或遗漏关键注意事项，提示词要求立即发起修订，在最终回答前完成。

- `skill_manage(action="create", name=..., content=...)` 接收含 YAML Frontmatter 的完整文件。新技能的元数据包含 name、description、category，类别从 compute、database、kubernetes、network、observability、application 中选择。
- `skill_manage(action="patch", name=..., old_text=..., new_text=...)` 只改本次已打开的正文，保留原元数据。每份技能在一轮调查中最多成功写入一次。旧版本的技能允许保留原来没有类别的元数据。
- [匹配与存储实现](../python/integration/skill_store.py)按精确匹配、空白归一化、相似行块依次尝试。模糊匹配使用 SequenceMatcher，要求相似度至少为 0.93，拒绝近似并列和重复命中。对太短、太长的模糊片段拒绝猜测。

写入有七项控制，包括名称校验、UTF-8 文件大小上限 100 KiB、类别白名单、Frontmatter 校验、同名及旧版本冲突检查、文本安全扫描和同目录临时文件原子替换。扫描覆盖部分凭据、指令覆盖、危险命令、隐藏控制字符等常见模式，不保证识别全部敏感信息或恶意文本。

每次 RCA 调查持有独立版本快照。发布或撤回后，当前调查继续读取旧快照，下一次调查按文件版本刷新。该机制保持调查期间的提示词稳定，不保证模型供应商的 Prompt Cache 命中率。
