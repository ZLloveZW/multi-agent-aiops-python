"""成组收集告警。窗口从首发算起，到期后才发给 RCA。"""

import asyncio
import hashlib
import json
from collections import OrderedDict, deque
from datetime import datetime, timedelta

from agents.base_agent import BaseAgent
from config.settings import settings
from core.clock import utcnow
from core.knowledge_graph import create_demo_knowledge_graph
from models.events import AgentType, AlertEvent, IncidentState, Severity
from models.time_series import EnsembleDetector


def series_key(service, metric, labels):
    # Trace 随请求变化，不能用于划分时序基线。
    stable = {
        k: v for k, v in labels.items() if k not in {"trace_id", "span_id", "request_id", "timestamp"}
    }
    raw = json.dumps([service, metric, stable], sort_keys=True).encode()
    return hashlib.sha256(raw).hexdigest()


class MonitorAgent(BaseAgent):
    def __init__(self, event_bus, topology=None, config=settings, clock=utcnow):
        super().__init__(AgentType.MONITOR, event_bus, "MonitorAgent")
        self.topology = topology or create_demo_knowledge_graph()
        self.detector = EnsembleDetector(min_votes=2)
        self.window = timedelta(seconds=config.aggregation_seconds)
        self.suppression = timedelta(seconds=config.dedup_seconds)
        self.clock = clock
        self.capacity = config.history_points
        self.history = OrderedDict()
        self.pending: dict[str, IncidentState] = {}
        self.recent: dict[str, tuple[datetime, str]] = {}

    def _related(self, group, alert):
        first = group.alert_event
        if any(
            first.labels.get(k) != alert.labels.get(k)
            for k in ("tenant", "cluster", "namespace", "environment", "env")
        ):
            return False
        if first.trace_id or alert.trace_id:
            return first.trace_id == alert.trace_id
        # 没有 Trace 时要求任意两个服务间至少有一个方向可达，避免合并兄弟分支。
        target = alert.target_service
        chain = set(self.topology.reachable(target)) | set(self.topology.reachable(target, upstream=True))
        return all(s == target or s in chain for s in group.related_services)

    def _aggregate(self, state, alert):
        now = alert.timestamp
        self.recent = {k: v for k, v in self.recent.items() if v[0] > now}
        for group in self.pending.values():
            if now - group.alert_event.timestamp >= self.window:
                continue
            for previous in group.alerts:
                if previous.fingerprint == alert.fingerprint:
                    previous.occurrences += 1
                    return group
        if alert.fingerprint in self.recent:
            state.incident_id = self.recent[alert.fingerprint][1]
            state.status = "suppressed"
            return state
        group = next(
            (
                g
                for g in self.pending.values()
                if now - g.alert_event.timestamp < self.window and self._related(g, alert)
            ),
            None,
        )
        if group is None:
            group = state
            group.status = "collecting"
            group.alert_event = alert
            self.pending[group.incident_id] = group
        alert.correlation_id = group.incident_id
        group.alerts.append(alert)
        if alert.target_service not in group.related_services:
            group.related_services.append(alert.target_service)
        self.recent[alert.fingerprint] = (now + self.suppression, group.incident_id)
        return group

    def pop_ready(self):
        now = self.clock()
        ready = [i for i, s in self.pending.items() if now - s.alert_event.timestamp >= self.window]
        return [self.pending.pop(i) for i in ready]

    async def process(self, state: IncidentState) -> IncidentState:
        data = state.metadata.pop("metric_data", None)
        if data is None:
            return await self._generate_demo_alert(state)
        metric, service = data["metric_name"], data["service"]
        labels = data.get("labels") or {}
        trace = data.get("trace_id") or labels.get("trace_id") or None
        current = float(data["value"])
        received_at = self.clock()
        key = series_key(service, metric, labels)
        samples = self.history.setdefault(key, deque(maxlen=self.capacity))
        self.history.move_to_end(key)
        if len(self.history) > 10000:
            self.history.popitem(last=False)
        if len(samples) < 20:
            samples.append(current)
            state.status = "warming_up"
            return state
        abnormal, score, results = await asyncio.to_thread(self.detector.detect, list(samples), current)
        if not abnormal:
            samples.append(current)
            state.status = "normal"
            return state
        # 异常样本不回填。跨 Trace 不共用静默期。
        direction = "high" if current > results[0].expected_value else "low"
        fingerprint = hashlib.sha256(f"{key}:{trace or ''}:{direction}".encode()).hexdigest()
        alert = AlertEvent(
            alert_name="anomaly_" + metric,
            target_service=service,
            timestamp=received_at,
            source="metrics",
            metric_name=metric,
            metric_value=current,
            labels=labels,
            trace_id=trace,
            fingerprint=fingerprint,
            votes={r.algorithm: r.is_anomaly for r in results},
            severity=Severity.CRITICAL if score > 5 else Severity.HIGH if score > 4 else Severity.MEDIUM,
            metadata={
                "direction": direction,
                "score": score,
                "expected": {r.algorithm: r.expected_value for r in results},
            },
        )
        return self._aggregate(state, alert)

    async def _generate_demo_alert(self, state):
        first = AlertEvent(
            alert_name="high_cpu_usage",
            target_service="order-service",
            source="demo",
            metric_name="cpu_usage_percent",
            metric_value=95.3,
            threshold=80,
            severity=Severity.HIGH,
            correlation_id=state.incident_id,
        )
        state.alert_event = first
        state.alerts = [first]
        state.related_services = [first.target_service]
        state.status = "investigating"
        return state
