# 01　第一次运行三 Agent

[教程目录](README.md) · [下一篇　告警如何变成事件](02-event-driven.md)

**目标**　让订单服务从 v3 回退到 v2，再用同一个案例复现拒绝和撤销。整个过程无需准备集群、模型密钥或外部数据库。

## 1. 先跑一次批准流程

在包含 [run_three_agents.py](../../run_three_agents.py) 的仓库根目录打开终端。建议使用 Python 3.12。若系统命令是 `python3.12` 或 Windows 的 `py -3.12`，将命令开头的 `python` 换成对应写法。

```bash
python --version
python run_three_agents.py --setup --demo approve
```

`--setup` 首次联网安装[应用依赖](../../python/requirements-core.txt)，创建或更新 `python/.venv`。`--demo approve` 使用预录的诊断响应，并模拟一次人工同意。执行结束后进程自动退出。

在输出里找这几行。风险分随 UTC 小时变化，这里只摘录固定部分。

```text
首发服务 api-gateway
诊断 订单服务 v3 发布后 CPU 升高，v2 对照实例保持正常
影响范围 ['api-gateway', 'order-service'] 0.182
回放修复后 CPU 样本 [40, 42, 41]
审批后状态 resolved
当前沙箱版本 2
```

## 2. 对照输入和输出

| 观察位置 | 发生的事 | 在代码中查看 |
| --- | --- | --- |
| 首发服务 | 网关连续异常两次，订单服务异常一次。两条告警记录共用一个事件 ID | [监控与聚合](../../python/agents/monitor_agent.py) |
| 诊断 | 演示响应提供订单服务两个版本的 CPU 对照。首发服务和建议修复的服务可以不同 | [离线响应](../../python/integration/replay.py) |
| 预演 | `rollback` 预计把 `release` 从 3 改到 2，影响订单服务和调用它的网关 | [修复策略](../../python/agents/heal_policy.py) |
| 审批 | 程序保存计划，关闭原编排器，用同一数据库重建工作流，再提交批准决定 | [演示脚本](../../python/demo.py) |
| 验证 | 用原来的正常历史判断三次回放读数。全部正常后才得到 `resolved` | [沙箱执行器](../../python/core/remediation.py) |

预热和聚合使用测试时钟推进，演示无需等待一个真实的 60 秒窗口。运行耗时不能用来推算生产故障的平均恢复时间。

## 3. 换一个决定

```bash
python run_three_agents.py --demo reject
python run_three_agents.py --demo rollback
```

| 参数 | 执行轨迹 | 最终状态 | 最终版本 |
| --- | --- | --- | --- |
| `approve` | 批准后回到 v2，复测正常 | `resolved` | 2 |
| `reject` | 拒绝计划，资源从未改变 | `rejected` | 3 |
| `rollback` | 批准后回到 v2，复测仍为 94、95、98，撤销本次操作 | `rolled_back` | 3 |

**容易混淆的地方**　这里有两次不同的「回退」。Playbook 中的 `rollback` 是计划内修复，试图用 v2 解决问题。演示参数 `--demo rollback` 则故意让验证失败，把资源从 v2 恢复到操作前的 v3。虽然最后都可能看到 v3，拒绝和执行失败的审计记录不同。

每次演示都使用新的临时数据库。要在终端以外查看同一事件，请使用[常驻 API](05-deploy.md)。

## 4. 选择下一种运行方式

| 想验证什么 | 命令 | 依赖与范围 |
| --- | --- | --- |
| 聚合、审批和验证分支 | `python run_three_agents.py --demo approve` | 只需应用环境，诊断响应预录 |
| 诊断引擎能否实际发起工具调用 | `python run_three_agents.py --setup` | 额外创建 `python/.venv-holmes`，脚本模型查询本机模拟数据源 |
| 接入自己的模型和数据 | `python run_three_agents.py --serve` | 完成完整安装和[模型配置](../holmesgpt.md)后运行，外部模型可能收费，执行仍限沙箱 |

完整联调成功时，最后会出现 `integration passed 4 PromQL queries`。这是四条联调路径的检查结果。模型质量需要另做[独立评测](../rca-evaluation.md)。

**练习**　运行 `reject` 后，为什么看不到 CPU 复测样本？在 [demo.py](../../python/demo.py) 中找到 `replay_probe`，再到[自愈节点](../../python/agents/heal_agent.py)查看拒绝后的路由。
