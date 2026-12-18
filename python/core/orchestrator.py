"""三个 Agent。每个归并窗口仅在关闭时触发一次 RCA 和自愈。"""

import asyncio

from agents.heal_agent import HealAgent
from agents.monitor_agent import MonitorAgent
from agents.rca_agent import RCAAgent
from config.settings import settings
from core.knowledge_graph import create_demo_knowledge_graph
from models.events import IncidentState


class Orchestrator:
    def __init__(self, event_bus, topology=None, config=settings, *, executor=None):
        self.event_bus = event_bus
        self.topology = topology or create_demo_knowledge_graph()
        self.monitor = MonitorAgent(event_bus, self.topology, config)
        self.rca = RCAAgent(event_bus, self.topology)
        self.heal = HealAgent(event_bus, self.topology, config, executor=executor)
        self.lock = asyncio.Lock()

    async def _investigate(self, state):
        state.status = "investigating"
        state.record(
            "aggregate",
            first=state.alert_event.event_id,
            services=state.related_services,
            occurrences=sum(a.occurrences for a in state.alerts),
        )
        await self.event_bus.publish("aiops.alerts", state.alert_event)
        state = await self.rca.handle(state)
        if state.error_message:
            state.status = "failed"
            return state
        state.record("rca", target=state.rca_event.target_service, confidence=state.rca_event.confidence)
        state = await self.heal.handle(state)
        if state.error_message:
            state.status = "failed"
        return state

    async def _flush(self):
        return [await self._investigate(state) for state in self.monitor.pop_ready()]

    async def flush(self):
        async with self.lock:
            return await self._flush()

    async def run(self, initial_state=None, metadata=None):
        async with self.lock:
            await self._flush()
            state = initial_state or IncidentState()
            state.metadata.update(metadata or {})
            state = await self.monitor.handle(state)
            if state.error_message:
                state.status = "failed"
            if state.status == "investigating":
                return await self._investigate(state)
            return state

    async def resume(self, incident, **decision):
        async with self.lock:
            return await self.heal.resume(incident, **decision)

    def get_checkpoint(self, incident_id):
        return self.monitor.pending.get(incident_id) or self.heal.get(incident_id)

    def get_workflow_status(self):
        return [a.get_metrics() for a in (self.monitor, self.rca, self.heal)]

    def close(self):
        self.heal.close()


async def run_demo():
    from core.event_bus import InMemoryEventBus

    flow = Orchestrator(InMemoryEventBus())
    try:
        print((await flow.run()).model_dump_json(indent=2))
    finally:
        flow.close()


if __name__ == "__main__":
    asyncio.run(run_demo())
