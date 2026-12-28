"""一个自愈 Agent 负责编排，审批节点与执行器各自校验权限和计划。"""

import asyncio
import hashlib
import json
import sqlite3
from threading import RLock
from typing import TypedDict

from config.settings import settings
from core.clock import utcnow
from core.knowledge_graph import create_demo_knowledge_graph
from core.remediation import InvalidPlan, Sandbox
from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, interrupt
from models.events import AgentType, ChangeEvent, EventType, HealEvent, IncidentState

from agents.base_agent import BaseAgent
from agents.heal_policy import (
    L0,
    L1,
    L2,
    REMEDIATION_PLAYBOOKS,
    RiskScorer,
    select_action,
)


class Workflow(TypedDict):
    case: dict


class ApprovalConflict(ValueError):
    pass


def save(state):
    state.updated_at = utcnow()
    return {"case": state.model_dump(mode="json")}


def digest(incident, heal):
    content = [
        incident,
        heal.target_service,
        heal.action_type,
        heal.action_params,
        heal.impacted_services,
        heal.blast_radius,
        heal.heal_level.value,
        heal.risk_score,
    ]
    return hashlib.sha256(json.dumps(content, sort_keys=True).encode()).hexdigest()


class HealAgent(BaseAgent):
    def __init__(self, event_bus, topology=None, config=settings, *, executor=None):
        super().__init__(AgentType.HEAL, event_bus, "HealAgent")
        self.topology = topology or create_demo_knowledge_graph()
        self.config = config
        self.executor = executor or Sandbox(config.state_db, config)
        self._lock = RLock()
        self._db = sqlite3.connect(config.state_db, check_same_thread=False, timeout=15)
        self._db.execute("CREATE TABLE IF NOT EXISTS incidents(id TEXT PRIMARY KEY, data TEXT)")
        g = StateGraph(Workflow)
        g.add_node("plan", self._plan)
        g.add_node("approval", self._approve)
        g.add_node("execute", self._execute)
        g.add_edge(START, "plan")
        g.add_conditional_edges("plan", lambda s: "approval" if s["case"]["status"] == "ready" else END)
        g.add_conditional_edges("approval", lambda s: "execute" if s["case"]["status"] == "approved" else END)
        g.add_edge("execute", END)
        self.graph = g.compile(checkpointer=SqliteSaver(self._db))

    def replace_topology(self, graph):
        # Do not swap a graph between the final impact check and execution.
        with self._lock:
            self.topology = graph

    def close(self):
        with self._lock:
            self._db.close()
            self.executor.close()

    def _risk(self, target, action):
        affected = sorted(self.topology.reachable(target, upstream=True))
        radius = len(affected) / len(self.topology.services()) if affected else 1.0
        level, score, factors = RiskScorer.assess(
            target,
            action,
            radius,
            utcnow().hour,
            self.executor.failure_rate(target, action),
            self.config.blast_radius_max_percent,
        )
        return affected, radius, level, score, factors

    def _verified_action(self, rca):
        """Apply the same admission rule when planning and resuming a persisted plan."""
        if (
            not rca
            or rca.metadata.get("backend") != "holmesgpt"
            or rca.metadata.get("status") != "confirmed"
            or not rca.target_service
            or not self.config.holmes_min_confidence <= rca.confidence <= 1.0
            or not any(
                e.get("type") == "holmes_tool" and e.get("tool") and e.get("tool_call_id") and e.get("quote")
                for e in rca.evidence
            )
        ):
            return None
        return select_action(rca.suggested_actions)

    def _plan(self, data):
        s = IncidentState.model_validate(data["case"])
        rca = s.rca_event
        action = self._verified_action(rca)
        if not action:
            s.status = "manual_review"
            reason = rca.metadata.get("reason") if rca else None
            s.record("manual_review", reason=reason or "unverified_diagnosis")
            return save(s)
        target = rca.target_service
        book = REMEDIATION_PLAYBOOKS[action]
        impacted, radius, level, score, factors = self._risk(target, action)
        if not impacted:
            level = L2
        h = HealEvent(
            rca_event_id=rca.event_id,
            heal_level=level,
            action_type=action,
            target_service=target,
            action_params={},
            estimated_impact=book.description,
            blast_radius=radius,
            impacted_services=impacted,
            risk_score=score,
            risk_factors=factors,
            correlation_id=s.incident_id,
        )
        s.heal_event = h
        s.record(
            "plan",
            action=action,
            target=target,
            impact=impacted,
            radius=radius,
            score=score,
            factors=factors,
            minimum=book.level.value,
            level=level.value,
        )
        if level == L2:
            s.status = "manual_review"
            s.record("manual_review", reason="L2 or unknown topology")
            return save(s)
        try:
            h.action_params = self.executor.preview(target, action)
        except InvalidPlan as error:
            s.status = "blocked"
            h.dry_run_result = str(error)
            s.record("dry_run_failed", reason=str(error))
            return save(s)
        h.dry_run_result = "sandbox_preview_passed"
        h.plan_digest = digest(s.incident_id, h)
        s.record("dry_run", preview=h.action_params, digest=h.plan_digest)
        s.change_event = ChangeEvent(heal_event_id=h.event_id, risk_score=score, correlation_id=s.incident_id)
        if level == L1:
            s.record("approval_requested", digest=h.plan_digest)
        s.status = "ready"
        return save(s)

    def _approve(self, data):
        s = IncidentState.model_validate(data["case"])
        h, change = s.heal_event, s.change_event
        if h.heal_level == L1:
            # 此节点恢复时从头重放，中断前没有写操作。
            answer = interrupt({"incident_id": s.incident_id, "plan": h.model_dump(mode="json")})
            ok = answer["approved"] is True and answer["digest"] == h.plan_digest
            change.approver = answer["actor"]
            change.reason = answer["reason"]
        else:
            ok = h.heal_level == L0
            change.approver = "policy"
            change.reason = "L0"
        change.approval_status = s.status = "approved" if ok else "rejected"
        change.event_type = EventType.CHANGE_APPROVED if ok else EventType.CHANGE_REJECTED
        s.record(s.status, actor=change.approver, reason=change.reason, digest=h.plan_digest)
        return save(s)

    def _execute(self, data):
        s = IncidentState.model_validate(data["case"])
        h = s.heal_event
        impacted, radius, level, _, _ = self._risk(h.target_service, h.action_type)
        if (
            s.change_event.approval_status != "approved"
            or self._verified_action(s.rca_event) != h.action_type
            or s.rca_event.target_service != h.target_service
            or s.rca_event.event_id != h.rca_event_id
            or level == L2
            or (h.heal_level == L0 and level != L0)
            or impacted != h.impacted_services
            or radius != h.blast_radius
            or h.plan_digest != digest(s.incident_id, h)
        ):
            result = "stale"
        else:
            result = self.executor.execute(s.incident_id, h)
        h.execution_result = result
        s.record("execution", mode="sandbox", result=result)
        if result in {"verified", "verification_failed", "rolled_back"}:
            s.record("verification", passed=result == "verified")
        if result == "verified":
            h.event_type = EventType.HEAL_COMPLETED
            s.status = "resolved"
        elif result == "rolled_back":
            h.event_type = EventType.HEAL_ROLLED_BACK
            s.status = result
            s.record("rollback", restored=h.action_params["before"])
        else:
            h.event_type = EventType.HEAL_FAILED
            s.status = result
        return save(s)

    def get(self, incident):
        with self._lock:
            row = self._db.execute("SELECT data FROM incidents WHERE id=?", (incident,)).fetchone()
            return IncidentState.model_validate_json(row[0]) if row else None

    def latest(self):
        with self._lock:
            return [
                IncidentState.model_validate_json(r[0])
                for r in self._db.execute("""
                    SELECT data FROM incidents
                    WHERE rowid IN (SELECT rowid FROM incidents ORDER BY rowid DESC LIMIT 50)
                       OR json_extract(data, '$.status') = 'pending_approval'
                    ORDER BY rowid DESC
                """)
            ]

    def _run(self, incident, state=None, decision=None):
        cfg = {"configurable": {"thread_id": incident}}
        with self._lock:
            snap = self.graph.get_state(cfg)
            if decision is not None:
                if snap.next != ("approval",) or not any(t.interrupts for t in snap.tasks):
                    raise ApprovalConflict("no pending approval")
                expected = snap.values["case"]["heal_event"]["plan_digest"]
                if expected != decision["digest"]:
                    raise ApprovalConflict("plan digest mismatch")
                message = Command(resume=decision)
            elif snap.values:
                prior = self.get(incident)
                if prior:
                    return prior
                message = None
            else:
                message = save(state)
            self.graph.invoke(message, cfg)
            final = self.graph.get_state(cfg)
            s = IncidentState.model_validate(final.values["case"])
            if any(t.interrupts for t in final.tasks):
                s.status = "pending_approval"
            if s.change_event:
                s.change_event.audit_log = s.audit.copy()
            with self._db:
                self._db.execute(
                    "INSERT OR REPLACE INTO incidents VALUES(?,?)", (incident, s.model_dump_json())
                )
            return s

    async def _dispatch(self, incident, **inputs):
        state = await asyncio.to_thread(self._run, incident, **inputs)
        if state.change_event:
            await self.event_bus.publish("aiops.audit", state.change_event)
        if state.heal_event:
            await self.event_bus.publish("aiops.events", state.heal_event)
        return state

    async def process(self, state):
        return await self._dispatch(state.incident_id, state=state)

    async def resume(self, incident, *, approved, digest, actor, reason=""):
        return await self._dispatch(
            incident, decision={"approved": approved, "digest": digest, "actor": actor, "reason": reason}
        )
