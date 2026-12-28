"""Scope RCA context, verify tool evidence and validate the proposed action."""

import asyncio
import json
import re
from collections import Counter, deque

from config.settings import settings
from core.evidence import check_consistency
from core.knowledge_graph import create_demo_knowledge_graph
from core.rca_client import InvestigationError, RCAClient, summarize_calls
from core.skill_learning import SKILLS, propose, stage
from models.events import AgentType, IncidentState, RCAEvent

from agents.base_agent import BaseAgent

LABELS = {
    "namespace",
    "cluster",
    "pod",
    "container",
    "instance",
    "job",
    "environment",
    "env",
    "region",
}


def alert_record(alert):
    return {
        "type": "metric_anomaly",
        "source": alert.source,
        **({"observed_at": alert.metadata["observed_at"]} if "observed_at" in alert.metadata else {}),
        "service": alert.target_service,
        "name": alert.metric_name or alert.alert_name,
        "value": alert.metric_value,
        "direction": alert.metadata.get("direction"),
        "latest": alert.metadata.get("latest", alert.metric_value),
        "peak": alert.metadata.get("peak", alert.metric_value),
        "last_seen": alert.metadata.get("last_seen", alert.timestamp.isoformat()),
        "baseline": alert.metadata.get("expected"),
        "votes": alert.votes,
        "first_seen": alert.timestamp.isoformat(),
        "trace_id": alert.trace_id,
        "count": alert.occurrences,
        "severity": alert.severity.value,
        "labels": {k: v for k, v in alert.labels.items() if k in LABELS},
    }


def topology_context(topology, services, depth):
    """Include silent dependencies. Rank by number of alerted services reaching each node."""
    known = topology.services()
    coverage = Counter()
    distance = Counter()
    for service in sorted(set(services) & known):
        seen = {service}
        queue = deque([(service, 0)])
        while queue:
            node, hops = queue.popleft()
            coverage[node] += 1
            distance[node] += hops
            if hops < depth:
                for dep in topology.get_dependencies(node):
                    if dep in known and dep not in seen:
                        seen.add(dep)
                        queue.append((dep, hops + 1))
    ranked = sorted(coverage, key=lambda s: (-coverage[s], distance[s], s))[:40]
    return [
        {
            "service": s,
            "coverage": coverage[s],
            "dependencies": sorted(set(topology.get_dependencies(s)).intersection(ranked)),
        }
        for s in ranked
    ]


def tool_text(name, data):
    """Match the diagnostic tool’s compact UTF-8 JSON. PromQL input and tool descriptions are not observations."""
    if name in {"execute_prometheus_instant_query", "execute_prometheus_range_query"}:
        # /api/chat in 0.49 serializes MetricsBasedResponse as a JSON string.
        if isinstance(data, str):
            try:
                data = json.loads(data)
            except (ValueError, RecursionError):
                return ""
        if not isinstance(data, dict) or data.get("status") != "success":
            return ""
        data = data.get("data")
        if not isinstance(data, dict) or not data.get("result"):
            return ""
    if isinstance(data, str):
        return data
    if isinstance(data, (dict, list)):
        try:
            return json.dumps(data, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
        except (ValueError, RecursionError):
            return ""
    return ""


def verified_evidence(report, calls):
    """Check tool IDs and literal quotes without retaining the raw transcript or tool parameters."""
    if not isinstance(calls, list) or not calls or not report.evidence:
        raise InvestigationError("missing_tool_evidence")
    by_id = {}
    for call in calls:
        if not isinstance(call, dict) or not isinstance(call.get("tool_call_id"), str):
            raise InvestigationError("invalid_tool_record")
        key = call["tool_call_id"]
        if key in by_id:
            raise InvestigationError("ambiguous_tool_record")
        by_id[key] = call
    hits = []
    pattern = r"(?<![\w.-])" + re.escape(report.target_service) + r"(?![\w.-])"
    for ref in report.evidence:
        call = by_id.get(ref.tool_call_id, {})
        result = call.get("result")
        name = call.get("tool_name")
        quote = ref.quote.strip()
        if (
            not isinstance(name, str)
            or not name
            or name.lower().split("__")[-1] in {
                "todowrite", "fetch_skill", "ops_cmdb", "suggestskills", "skill_view", "skill_manage",
            }
            or not isinstance(result, dict)
            or result.get("status") != "success"
            or result.get("error")
            or result.get("return_code") not in (None, 0)
            or len(quote) < 8
            or quote not in tool_text(name, result.get("data"))
        ):
            raise InvestigationError("unverified_tool_evidence")
        hits.append(
            {
                "type": "holmes_tool",
                "tool": name,
                "tool_call_id": ref.tool_call_id,
                "quote": quote,
            }
        )
    if not any(re.search(pattern, h["quote"]) for h in hits):
        raise InvestigationError("target_not_in_evidence")
    return hits


class RCAAgent(BaseAgent):
    def __init__(self, event_bus, knowledge_graph=None, config=settings, *, client=None, skill_root=SKILLS):
        super().__init__(AgentType.RCA, event_bus, "RCAAgent")
        self.skill_root = skill_root
        self.topology = knowledge_graph or create_demo_knowledge_graph()
        self.config = config
        self.client = client or RCAClient(config)
        self.slots = asyncio.Semaphore(config.holmes_concurrency)

    async def process(self, state: IncidentState) -> IncidentState:
        first = state.alert_event
        if first is None:
            raise ValueError("RCA requires an alert")
        alerts = state.alerts or [first]
        services = list(dict.fromkeys(a.target_service for a in alerts))
        observations = [alert_record(a) for a in alerts]
        candidates = topology_context(self.topology, services, self.config.rca_max_depth)
        context = {
            "incident_id": state.incident_id,
            "first_service": first.target_service,
            "alerts": sorted(observations, key=lambda a: (a["first_seen"], a["service"], a["name"])),
            "candidates": candidates,
        }
        event = RCAEvent(
            alert_event_id=first.event_id,
            correlation_id=state.incident_id,
            root_cause="现有证据不足以确认根因，需人工排查",
            confidence=0,
            affected_services=services,
            evidence=observations,
            suggested_actions=[],
            metadata={
                "backend": "holmesgpt", "status": "manual_review",
                "candidates": [{"service": c["service"], "coverage": c["coverage"]} for c in candidates],
            },
        )
        try:
            async with self.slots:
                report, calls = await self.client.investigate(context)
            event.metadata["tool_steps"] = [
                {"name": item["name"][:128], "success": item["success"]}
                for item in summarize_calls(calls)[:50] if item["name"]
            ]
            if report.status != "confirmed":
                raise InvestigationError("inconclusive")
            if report.target_service not in {x["service"] for x in candidates}:
                raise InvestigationError("out_of_scope_target")
            hits = verified_evidence(report, calls)
            event.evidence.extend(hits)
            check_consistency(report, calls)
            event.target_service = report.target_service
            event.root_cause = report.root_cause
            event.confidence = report.confidence
            if report.confidence < self.config.holmes_min_confidence:
                raise InvestigationError("low_confidence")
            if report.action == "none":
                raise InvestigationError("no_playbook")
            event.suggested_actions = [report.action]
            event.metadata["status"] = "confirmed"
        except InvestigationError as exc:
            event.metadata["reason"] = str(exc)
        inbox = self.config.skill_review_dir
        if event.metadata["status"] == "confirmed" and inbox is not None:
            try:
                check = propose(calls, hits, observations, report.target_service)
                if check:
                    key = await asyncio.to_thread(stage, check, self.skill_root, inbox)
                    if key:
                        event.metadata["skill_candidate"] = key
            except (OSError, ValueError):
                # Learning is optional. Never lose a verified diagnosis to a review queue failure.
                event.metadata["skill_review"] = "unavailable"
        state.rca_event = event
        await self.event_bus.publish("aiops.events", event)
        return state
