# 多 Agent 智能运维系统

## Python 项目简历模板

**技术栈**　Python、LangGraph、FastAPI、Neo4j、MCP、Prometheus、Loki、SQLite

- **监控告警 Agent**　融合 3σ、EWMA 与孤立森林，通过动态基线与多数投票识别指标异常，结合指纹去重、时间窗口和调用链聚合告警，为根因分析提供故障上下文。
- **根因分析 Agent**　结合 ReAct 与 Neo4j 服务依赖图谱，使用 BFS 筛选并排序候选根因，通过 MCP 关联 Prometheus 指标、Loki 日志与 CMDB 快照，逐条核验诊断证据。
- **Skills 自进化**　按索引、正文和支撑文件三级渐进式披露排障知识，支持任务结束前自主创建技能和即时自改进。通过模糊匹配、原子写入与会话快照控制修订范围和生效时机。在 8 组模拟故障中新增 3 个技能、修订 5 个，16 次跨服务正反例回放均通过。
- **故障自愈 Agent**　用 LangGraph 编排 Playbook，反向遍历拓扑评估影响范围，结合多维风险评分、预演和分级审批，在 SQLite 沙箱中实现断点续批、熔断与回滚。
- **评测体系**　集成 307 个开源运维评测用例，自建 6 个故障回归场景，接入 LLM-as-a-Judge。选用 DeepSeek V4 Pro 的公开快速评测作为参考基线，22 项通过 19 项（86%），平均耗时 55.6 秒，平均每项成本 0.04 美元。

### 单条根因分析经历

**根因分析 Agent**　结合 ReAct 与 Neo4j 服务依赖图谱，通过 BFS 筛选候选根因，利用 MCP 关联 Prometheus 指标、Loki 日志与 CMDB 快照。设计 Skills 自进化机制，采用三级渐进式披露，初始技能文本较全量加载减少 89.6%。基于排障轨迹自动创建技能，通过模糊匹配修订已有步骤。在 8 组模拟故障中新增 3 个技能、改进 5 个，16 次跨服务回放均通过。

[自动模式实测与复现](../auto-skills.md) · [逐项报告](../../python/evaluation/auto-skill-replay.json)　按 o200k_base 统计，8 份技能文件共 1,602 tokens，初始目录为 166 tokens。该比例仅计技能文本。脚本模型使用合成数据，实际调用本地工具，覆盖 8 个正例和 8 个反例。3 个新增技能与 5 个原有技能共计 8 个。评审与自动模式使用相同的场景，不叠加统计，也未测量真实模型的成功率增益。

[评测范围与复现方式](../rca-evaluation.md) · [公开基线来源](https://holmesgpt.dev/dev/development/evaluations/history/results_20261104_150441/)

公开基线与本项目的实测数据需分开说明。307 是导入的用例定义数，22 是上游快速评测的样本数，6 是项目自建合成场景数。脚本模型可验证流程，无法估计真实模型的根因定位准确率。

---

以下 Java 和 Go 模板仅供历史参考，其中的架构和性能数字不代表当前 Python 项目。

## 模板二：Java 后端方向

```
多 Agent 智能运维平台 (AIOps)                         2025.xx - 至今
技术栈：Java 21 / Spring Boot 3 / Spring Kafka / Spring Data Neo4j / Prometheus

● 基于 Spring Boot 构建企业级多 Agent 运维平台，采用策略模式 + 模板方法模式
  + 责任链模式实现 Agent 编排，通过 Kafka 事件总线实现 Agent 间异步解耦

● 使用 Spring Data Neo4j 构建服务拓扑知识图谱，支持 Cypher 多跳查询的
  根因分析算法，将故障定位时间从平均 40 分钟缩短至 5 分钟

● 实现 ConcurrentHashMap + DoubleSummaryStatistics 的高性能时序异常检测，
  支持 3-Sigma 统计异常检测，告警准确率 92%

● 设计 L0/L1/L2 分级审批 + 熔断器模式（AtomicInteger 无锁计数），
  60%+ 常见故障实现自动修复，支持 Prometheus + Micrometer 全链路指标暴露
```

## 模板三：Go / 云原生方向

```
多 Agent 智能运维系统 (AIOps)                         2025.xx - 至今
技术栈：Go 1.23 / Gin / sarama (Kafka) / Neo4j / Prometheus / Kubernetes

● 基于 Go interface + goroutine/channel 构建轻量级多 Agent 编排框架，
  4 个 Agent 通过 Kafka 事件总线异步协作，支持条件路由和失败重试

● 使用 sync.Map + atomic 操作实现无锁高并发的时序数据存储和异常检测，
  单实例支持 10K+ QPS 的指标处理吞吐量

● 实现知识图谱驱动的根因分析（BFS 遍历 + 贝叶斯推理），MTTR 降低 87%

● 设计 goroutine 安全的熔断器（CLOSED/OPEN/HALF_OPEN 状态机），
  配合 dry-run + 爆炸半径评估的安全护栏链，保障自愈操作安全性
```

---

## 简历 Tips

### DO ✓

- 每条用「动作 + 方法 + 量化结果」结构
- 技术栈写具体版本号（Spring Boot 3 而不是 Spring Boot）
- 量化数据要合理（不要写 99.99% 之类夸张的数据）
- 项目描述 4 条即可，控制在半页以内

### DON'T ✗

- 不要写"参与了 xx 项目"，要写"设计并实现了 xx"
- 不要罗列技术栈不解释做了什么
- 不要写"负责后端开发"，要写具体负责的模块
- 数据不要太夸张（面试官会追问细节）
