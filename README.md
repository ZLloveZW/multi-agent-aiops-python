# Multi-Agent AIOps

**把一串告警整理成一次故障，查清原因，再决定是否采取行动。**

网关连续两次告警，订单服务也出现 CPU 峰值。要重启网关，还是回退订单服务的版本？这个项目用一组可重复的故障演示，带你查看诊断证据、预计影响和修复结果。

[打开控制台](#打开控制台) · [快速运行](#快速运行) · [接入数据](docs/diagnosis.md) · [调用 API](docs/api.md) · [阅读架构](docs/architecture.md)

> 默认演示使用模拟数据和脚本模型，无需 API 密钥或 Kubernetes 集群。所有修复都在本地 SQLite 沙箱中执行。

## 打开控制台

在仓库根目录启动应用和 Prometheus。

```bash
docker compose -f python/docker-compose.yml up --build -d
```

访问[本机控制台](http://127.0.0.1:8000/console/)，打开订单服务事件，查看告警、工具证据、影响范围和审批记录。首次启动会在新数据库中生成一条演示事件。启用审批、接入真实数据或不用 Docker 时，请看[部署指南](docs/deployment.md)。

![订单服务故障的诊断证据与待审批方案](docs/images/console.png)

## 快速运行

在仓库根目录用 **Python 3.12** 运行。第一次需要联网安装依赖，脚本会在 `python/.venv` 下创建或更新虚拟环境。

```bash
python run_three_agents.py --setup --demo approve
```

这条命令使用预录的诊断响应，模拟一次批准操作。程序会重建工作流并从审批处继续。看到以下三行，就说明订单服务已在沙箱中回退到 v2，复测通过。

```text
回放修复后 CPU 样本 [40, 42, 41]
审批后状态 resolved
当前沙箱版本 2
```

## 读懂一次故障

| 阶段 | 演示中发生了什么 |
| --- | --- |
| 监控告警 | 将同一条调用链上的 3 次异常合为 1 个事件，保留首发服务和重复次数。 |
| 根因分析 | 对照日志和两个版本的指标，发现订单服务 v3 的 CPU 为 95%，v2 为 41%。 |
| 故障自愈 | 预演从 v3 回到 v2，列出受影响的网关与订单服务，等待审批。批准后再次检查 CPU。 |

安装完成后，任选一条命令体验不同的处置结果。每次运行都使用新的临时数据库。

| 想试的情况 | 命令 | 最终状态 |
| --- | --- | --- |
| 批准后指标恢复 | `python run_three_agents.py --demo approve` | `resolved` |
| 值班人员拒绝 | `python run_three_agents.py --demo reject` | `rejected` |
| 批准后指标仍异常，撤销变更 | `python run_three_agents.py --demo rollback` | `rolled_back` |

## 运行完整联调

```bash
python run_three_agents.py --setup
```

这一步会安装并直接运行仓库内的诊断代码，通过本地工具查询模拟指标和日志，检查重启续批与重复审批。末尾出现 `integration passed 4 PromQL queries` 表示联调通过。再次运行可省略 `--setup`。从旧版升级时也请执行一次完整安装，刷新本地源码路径。

## 继续使用

- **接入自己的环境**　[配置模型和只读数据源](docs/diagnosis.md) · [提交指标和审批](docs/api.md) · [更新服务依赖和验证恢复](docs/operations.md)
- **了解实现**　[三个 Agent 如何协作](docs/architecture.md) · [排障技能如何更新](docs/auto-skills.md)
- **验证效果**　[复现评测与对照实验](docs/rca-evaluation.md) · [查看自动化测试](python/tests/)

[项目路线图](docs/project-plan.md) · [Apache-2.0 许可](LICENSE)

根因分析使用第三方开源推理引擎。组件来源、版本、许可与本项目的开发范围见[第三方组件说明](THIRD_PARTY_NOTICES.md)。
