import asyncio
import json
from datetime import datetime, timedelta

import httpx
import pytest

from agents.monitor_agent import series_key
from config.settings import Settings
from core.event_bus import InMemoryEventBus
from core.holmes import HolmesClient
from core.orchestrator import Orchestrator
from integration.replay import replay
from models.time_series import EnsembleDetector


@pytest.fixture
def flow(tmp_path):
    cfg = Settings(state_db=str(tmp_path / "events.sqlite"), holmes_url=None)
    app = Orchestrator(InMemoryEventBus(), config=cfg)
    app.monitor.clock = lambda: datetime(2026, 1, 2, 11)
    yield app
    app.close()


def advance(flow, seconds):
    now = flow.monitor.clock() + timedelta(seconds=seconds)
    flow.monitor.clock = lambda: now


async def sample(flow, svc, value, trace=None, labels=None, metric="cpu_usage_percent"):
    return await flow.run(
        metadata={
            "metric_data": {
                "metric_name": metric,
                "service": svc,
                "value": value,
                "labels": labels or {},
                "trace_id": trace,
            }
        }
    )


async def warm(flow, svc, labels=None):
    for i in range(20):
        s = await sample(flow, svc, 40 + i % 3, f"warm-{i}", labels)
        assert s.status == "warming_up"


def test_flat_baseline_uses_two_votes_without_current_sample():
    alert, _, votes = EnsembleDetector().detect([25.0] * 20, 90)
    assert alert
    assert [v.is_anomaly for v in votes] == [True, True, False]
    assert not EnsembleDetector().detect([25.0] * 19, 90)[0]
    assert not EnsembleDetector().detect([25.0] * 20, 25.01)[0]


@pytest.mark.asyncio
async def test_window_to_rca_and_heal(flow):
    flow.rca.client = replay(flow.heal.config)
    for svc in ["api-gateway", "order-service"]:
        await warm(flow, svc)
    a = await sample(flow, "api-gateway", 90, "trace", {"span_id": "1"})
    assert a.status == "collecting"
    assert len(a.alert_event.votes) == 3 and sum(a.alert_event.votes.values()) >= 2
    b = await sample(flow, "api-gateway", 91, "trace", {"span_id": "2"})
    advance(flow, 59)
    c = await sample(flow, "order-service", 93, "trace")
    assert a.incident_id == b.incident_id == c.incident_id
    assert not await flow.flush()
    assert not flow.event_bus.get_event_log()
    advance(flow, 1)
    (s,) = await flow.flush()
    assert s.status == "pending_approval"
    assert s.alert_event.target_service == "api-gateway"
    assert s.alert_event.occurrences == 2 and len(s.alerts) == 2
    assert s.rca_event.affected_services == ["api-gateway", "order-service"]
    assert s.rca_event.evidence[0]["count"] == 2
    assert s.heal_event.target_service == "order-service"
    assert (
        len([x for x in flow.event_bus.get_event_log() if x["event"]["event_type"] == "rca.completed"]) == 1
    )
    assert not await flow.flush()
    duplicate = await sample(flow, "api-gateway", 97, "trace")
    assert duplicate.status == "suppressed" and duplicate.incident_id == a.incident_id
    assert all(max(samples) <= 42 for samples in flow.monitor.history.values())
    advance(flow, 240)
    assert (await sample(flow, "api-gateway", 95, "trace")).incident_id != a.incident_id


@pytest.mark.asyncio
async def test_service_pod_trace_and_namespace_isolation(flow):
    await warm(flow, "api-gateway", {"pod": "a", "namespace": "dev"})
    assert (
        await sample(flow, "api-gateway", 90, "id", {"pod": "b", "namespace": "dev"})
    ).status == "warming_up"
    assert (
        await sample(flow, "order-service", 90, "id", {"pod": "a", "namespace": "dev"})
    ).status == "warming_up"
    a = await sample(flow, "api-gateway", 90, "id", {"namespace": "dev", "pod": "a"})
    b = await sample(flow, "api-gateway", 90, "another", {"namespace": "dev", "pod": "a"})
    c = await sample(flow, "api-gateway", 90, None, {"namespace": "dev", "pod": "a"})
    await warm(flow, "api-gateway", {"pod": "a", "namespace": "prod"})
    d = await sample(flow, "api-gateway", 90, "id", {"namespace": "prod", "pod": "a"})
    assert len({s.incident_id for s in (a, b, c, d)}) == 4
    key = series_key("api-gateway", "cpu_usage_percent", {"namespace": "dev", "pod": "a"})
    assert len(flow.monitor.history[key]) == 20


@pytest.mark.asyncio
async def test_topology_fallback_does_not_join_siblings(flow):
    for svc in (
        "order-service",
        "payment-service",
        "inventory-service",
        "notification-service",
    ):
        await warm(flow, svc)
    parent, child, sibling, unrelated = await asyncio.gather(
        *[
            sample(flow, s, 95)
            for s in (
                "order-service",
                "payment-service",
                "inventory-service",
                "notification-service",
            )
        ]
    )
    assert parent.incident_id == child.incident_id
    assert len({parent.incident_id, sibling.incident_id, unrelated.incident_id}) == 3


@pytest.mark.asyncio
async def test_boundary_starts_fresh_group(flow):
    await warm(flow, "api-gateway")
    await warm(flow, "order-service")
    old = await sample(flow, "api-gateway", 92, "same")
    advance(flow, 60)
    new = await sample(flow, "order-service", 95, "same")
    assert new.incident_id != old.incident_id
    assert flow.get_checkpoint(old.incident_id).status != "collecting"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "metric,value,direction",
    [("unknown", 100, "high"), ("cpu_usage_percent", 1, "low")],
)
async def test_no_default_action_without_diagnosis(flow, metric, value, direction):
    requests = []

    def inconclusive(request):
        requests.append(json.loads(json.loads(request.content)["ask"]))
        report = {
            "status": "inconclusive",
            "root_cause": "证据不足",
            "target_service": "",
            "confidence": 0,
            "action": "none",
            "evidence": [],
        }
        return httpx.Response(200, json={"analysis": json.dumps(report), "tool_calls": []})

    cfg = Settings(holmes_url="https://holmes.invalid")
    flow.rca.client = HolmesClient(cfg, transport=httpx.MockTransport(inconclusive))
    for x in [40] * 20 + [value]:
        await sample(flow, "order-service", x, metric=metric)
    advance(flow, 61)
    (case,) = await flow.flush()
    (request,) = requests
    (alert,) = request["alerts"]
    assert alert["name"] == metric and alert["direction"] == direction
    assert case.status == "manual_review" and case.heal_event is None
    assert case.rca_event.metadata["reason"] == "inconclusive"
