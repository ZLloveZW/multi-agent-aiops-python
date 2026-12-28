"""演示一次窗口聚合、审批重启和修复后指标回放。只使用临时数据库。"""

import argparse
import asyncio
import tempfile
from pathlib import Path

from agents.monitor_agent import series_key
from config.settings import Settings
from core.clock import utcnow
from core.event_bus import InMemoryEventBus
from core.orchestrator import Orchestrator
from core.remediation import Sandbox
from models.time_series import EnsembleDetector


async def run(path, choice, *, live=False, config=None):
    cfg = config or Settings(state_db=str(path), aggregation_seconds=60, blast_radius_max_percent=0.2)
    holmes = None
    if not live:
        from integration.replay import replay

        print("离线回放，使用预录的诊断结果，不调用模型")
        holmes = replay(cfg)
    else:
        print("本地源码诊断" if cfg.rca_channel else "外部诊断服务")
    flow = Orchestrator(InMemoryEventBus(), config=cfg, holmes=holmes)
    metric = "cpu_usage_percent"
    start = utcnow()
    flow.monitor.clock = lambda: start

    async def feed(service, value):
        return await flow.run(
            metadata={
                "replay": not live,
                "metric_data": {
                    "metric_name": metric,
                    "value": value,
                    "service": service,
                    "trace_id": "checkout-42",
                }
            }
        )

    try:
        for service in ("api-gateway", "order-service"):
            for n in range(20):
                await feed(service, 40 + n % 3)
        await feed("api-gateway", 93)
        await feed("api-gateway", 95)
        await feed("order-service", 91)
        flow.monitor.clock = lambda: start + flow.monitor.window
        (pending,) = await flow.flush()
        print("首发服务", pending.alert_event.target_service)
        print("告警及票数", [(a.target_service, a.occurrences, a.votes) for a in pending.alerts])
        if not pending.rca_event:
            raise RuntimeError("调查执行失败")
        print("诊断", pending.rca_event.root_cause)
        if pending.status != "pending_approval":
            print("未进入 L1 审批", pending.status, pending.rca_event.metadata)
            return pending
        h = pending.heal_event
        print("预演", h.action_type, h.action_params)
        print("影响范围", h.impacted_services, round(h.blast_radius, 3))
        print("风险与审批", h.risk_score, h.heal_level.value, pending.status)
        if choice == "pending":
            return pending
        history = list(flow.monitor.history[series_key("order-service", metric, {})])
    finally:
        flow.close()

    def replay_probe(service, plan):
        readings = [40, 42, 41] if choice == "approve" else [94, 95, 98]
        print("回放修复后 CPU 样本", readings)
        detector = EnsembleDetector()
        return all(not detector.detect(history, x)[0] for x in readings)

    # 重建整个工作流。这里的审批决定来自命令行选项，HTTP 审批另有令牌校验。
    sandbox = Sandbox(cfg.state_db, cfg, probe=replay_probe)
    restored = Orchestrator(InMemoryEventBus(), config=cfg, executor=sandbox)
    try:
        state = await restored.resume(
            pending.incident_id,
            approved=choice != "reject",
            actor="demo",
            digest=h.plan_digest,
            reason="手动选择演示分支",
        )
        print("审批后状态", state.status)
        print("当前沙箱版本", sandbox.snapshot(h.target_service, h.action_params["field"])[0])
        return state
    finally:
        restored.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("choice", choices=["approve", "reject", "rollback"])
    parser.add_argument("--live", action="store_true", help="使用已配置的外部诊断服务")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as path:
        asyncio.run(run(Path(path) / "demo.sqlite", args.choice, live=args.live))
