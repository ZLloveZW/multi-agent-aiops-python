"""基于聚合事件与拓扑快照推断根因。保留原有启发式故障模式。"""

import logging
from typing import Any

from agents.base_agent import BaseAgent
from core.event_bus import EventBus
from core.knowledge_graph import create_demo_knowledge_graph
from models.events import (
    AgentType,
    IncidentState,
    RCAEvent,
)

logger = logging.getLogger(__name__)


# 常见故障模式与根因的映射
FAULT_PATTERNS = {
    "high_cpu_usage": [
        {
            "root_cause": "上游服务请求量激增导致 CPU 过载",
            "evidence_pattern": "request_rate_increase",
            "base_probability": 0.35,
            "suggested_actions": ["scale_up", "rate_limit"],
        },
        {
            "root_cause": "内存泄漏导致 GC 频繁触发",
            "evidence_pattern": "memory_leak",
            "base_probability": 0.25,
            "suggested_actions": ["restart_pod", "heap_dump"],
        },
        {
            "root_cause": "近期代码部署引入性能退化",
            "evidence_pattern": "recent_deploy",
            "base_probability": 0.30,
            "suggested_actions": ["rollback", "profiling"],
        },
        {
            "root_cause": "下游服务响应慢导致线程池耗尽",
            "evidence_pattern": "downstream_slow",
            "base_probability": 0.10,
            "suggested_actions": ["circuit_breaker", "timeout_adjust"],
        },
    ],
    "high_memory_usage": [
        {
            "root_cause": "内存泄漏（未释放的对象引用）",
            "evidence_pattern": "memory_leak",
            "base_probability": 0.50,
            "suggested_actions": ["restart_pod", "heap_dump"],
        },
        {
            "root_cause": "缓存未设置过期策略",
            "evidence_pattern": "cache_overflow",
            "base_probability": 0.30,
            "suggested_actions": ["clear_cache", "set_ttl"],
        },
    ],
    "high_error_rate": [
        {
            "root_cause": "下游依赖服务不可用",
            "evidence_pattern": "dependency_down",
            "base_probability": 0.40,
            "suggested_actions": ["check_dependency", "circuit_breaker"],
        },
        {
            "root_cause": "近期配置变更导致异常",
            "evidence_pattern": "recent_config_change",
            "base_probability": 0.35,
            "suggested_actions": ["rollback_config", "review_change"],
        },
    ],
}


class BayesianReasoner:
    """贝叶斯推理引擎

    P(Cause|Evidence) = P(Evidence|Cause) * P(Cause) / P(Evidence)

    面试要点：
    - 先验概率 P(Cause) 来自历史故障统计
    - 似然 P(Evidence|Cause) 来自当前证据的匹配度
    - 后验概率就是最终的根因置信度
    """

    @staticmethod
    def compute_posterior(
        prior: float,
        likelihood: float,
        evidence_probability: float = 0.5,
    ) -> float:
        if evidence_probability == 0:
            return 0.0
        posterior = (likelihood * prior) / evidence_probability
        return min(posterior, 1.0)


class RCAAgent(BaseAgent):
    """根因分析 Agent"""

    def __init__(self, event_bus: EventBus, knowledge_graph=None):
        super().__init__(AgentType.RCA, event_bus, "RCAAgent")
        self._kg = knowledge_graph or create_demo_knowledge_graph()
        self._reasoner = BayesianReasoner()

    async def process(self, state: IncidentState) -> IncidentState:
        alert = state.alert_event
        if not alert:
            logger.warning("[RCAAgent] No alert event to analyze")
            return state

        logger.info(f"[RCAAgent] Analyzing alert: {alert.alert_name} on {alert.target_service}")

        alerts = state.alerts or [alert]
        services = list(dict.fromkeys(a.target_service for a in alerts))
        # 仅当所有告警服务都指向唯一的已告警下游时才允许针对该服务规划。
        paths = [set(self._kg.reachable(s)) | {s} for s in services]
        targets = set(services).intersection(*paths)
        target = next(iter(targets)) if len(targets) == 1 else None
        focus = next((a for a in alerts if a.target_service == target), alert)
        evidence = [
            {
                "type": "metric_anomaly",
                "source": a.source,
                "service": a.target_service,
                "name": a.metric_name,
                "value": a.metric_value,
                "votes": a.votes,
                "first_seen": a.timestamp.isoformat(),
                "trace_id": a.trace_id,
                "count": a.occurrences,
            }
            for a in alerts
        ]
        node = self._kg.get_node(target) if target else None
        for item in (node or {}).get("properties", {}).get("recent_changes", []):
            evidence.append({"type": "recent_change", "source": "topology", "detail": str(item)})
        # 现有故障模板只解释向上偏离，禁止将低负载误当作过载。
        supported = target and focus.metadata.get("direction", "high") == "high"
        candidates = self._get_fault_candidates(focus.alert_name) if supported else []
        root_cause, confidence, actions = self._bayesian_inference(candidates, evidence)

        rca_event = RCAEvent(
            alert_event_id=alert.event_id,
            root_cause=root_cause,
            confidence=confidence,
            affected_services=services,
            target_service=target,
            evidence=evidence,
            suggested_actions=actions,
            correlation_id=state.incident_id,
        )

        state.rca_event = rca_event
        await self.event_bus.publish("aiops.events", rca_event)

        logger.info(f"[RCAAgent] Root cause: {root_cause} (confidence: {confidence:.2f})")
        return state

    def _get_fault_candidates(self, alert_name):
        metric = alert_name.removeprefix("anomaly_")
        aliases = {
            "cpu_usage_percent": "high_cpu_usage",
            "cpu_usage": "high_cpu_usage",
            "memory_usage_percent": "high_memory_usage",
            "memory_usage": "high_memory_usage",
            "error_rate": "high_error_rate",
        }
        return FAULT_PATTERNS.get(aliases.get(metric, metric), [])

    def _bayesian_inference(
        self,
        candidates: list[dict[str, Any]],
        evidence: list[dict[str, Any]],
    ) -> tuple[str, float, list[str]]:
        """贝叶斯推理选出最可能的根因"""
        has_recent_change = any(e["type"] == "recent_change" for e in evidence)

        best_cause = "Unknown"
        best_confidence = 0.0
        best_actions = []

        for candidate in candidates:
            prior = candidate["base_probability"]

            likelihood = 0.5
            if candidate["evidence_pattern"] == "recent_deploy" and has_recent_change:
                likelihood = 0.9
            elif candidate["evidence_pattern"] == "recent_config_change" and has_recent_change:
                likelihood = 0.85
            elif candidate["evidence_pattern"] in ("memory_leak", "request_rate_increase"):
                likelihood = 0.6

            posterior = self._reasoner.compute_posterior(prior, likelihood)

            if posterior > best_confidence:
                best_confidence = posterior
                best_cause = candidate["root_cause"]
                best_actions = candidate["suggested_actions"]

        return best_cause, round(best_confidence, 3), best_actions
