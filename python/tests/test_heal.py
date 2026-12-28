import asyncio

import pytest
from agents.heal_agent import ApprovalConflict
from agents.heal_policy import L0, L1, L2, RiskScorer
from api.main import app
from config.settings import Settings, settings
from core.event_bus import InMemoryEventBus
from core.knowledge_graph import InMemoryKnowledgeGraph
from core.orchestrator import Orchestrator
from core.remediation import Sandbox
from fastapi.testclient import TestClient
from integration.replay import replay
from models.events import EventType, IncidentState, RCAEvent
from pydantic import SecretStr


@pytest.fixture
def config(tmp_path):
    return Settings(state_db=str(tmp_path / "test.sqlite"))


@pytest.fixture
def flow(config):
    f = Orchestrator(InMemoryEventBus(), config=config, holmes=replay(config))
    yield f
    f.close()


def case(action, service="order-service", confidence=0.95):
    return IncidentState(
        rca_event=RCAEvent(
            alert_event_id="case",
            target_service=service,
            root_cause="test",
            confidence=confidence,
            affected_services=[service],
            metadata={"backend": "holmesgpt", "status": "confirmed"},
            evidence=[
                {
                    "type": "holmes_tool",
                    "tool": "read_snapshot",
                    "tool_call_id": "case",
                    "quote": service + " test measurement",
                }
            ],
            suggested_actions=[action],
        )
    )


def decision(state, approved=True):
    return {
        "approved": approved,
        "digest": state.heal_event.plan_digest,
        "actor": "oncall",
        "reason": "test",
    }


def test_reverse_bfs_cycle_and_hosts():
    graph = InMemoryKnowledgeGraph()
    for service in ("x", "y", "z", "w"):
        graph.add_node(service, "microservice")
    graph.add_node("vm", "host")
    for a, b in [("x", "y"), ("y", "z"), ("z", "y"), ("x", "z")]:
        graph.add_relationship(a, b, "DEPENDS_ON")
    graph.add_relationship("x", "vm", "RUNS_ON")
    assert set(graph.reachable("z", upstream=True)) == {"x", "y", "z"}
    assert set(graph.reverse_bfs_trace("z")) == {"x", "y"}
    assert graph.compute_impact_score("z") == 0.75
    assert graph.compute_impact_score("x") == 0.25
    assert graph.compute_impact_score("unknown") == 1


def test_policy_floor_and_weights():
    level, score, factors = RiskScorer.assess("order-service", "scale_up", 0.2, 14, 0.1, 0.2)
    assert level == L0 and score == pytest.approx(0.2275) and len(factors) == 5
    assert RiskScorer.assess("test", "rollback", 0.01, 14, 0, 0.2)[0] == L1
    assert RiskScorer.assess("test", "scale_up", 0.21, 14, 0, 0.2)[0] == L2
    assert RiskScorer.assess("order-service", "scale_up", 0.2, 14, 1, 0.2)[0] == L1


@pytest.mark.asyncio
@pytest.mark.parametrize("action", ["scale_up", "restart_pod", "rate_limit", "circuit_breaker"])
async def test_auto_approval_always_precedes_effect(flow, action):
    state = await flow.heal.process(case(action))
    assert state.status == "resolved"
    assert state.heal_event.execution_result == "verified"
    assert state.heal_event.impacted_services == ["api-gateway", "order-service"]
    assert [a["stage"] for a in state.audit] == ["plan", "dry_run", "approved", "execution", "verification"]
    assert flow.heal.executor.execute(state.incident_id, state.heal_event) == "verified"
    assert flow.heal.executor.db.execute("select count(*) from attempts").fetchone()[0] == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("action", ["rollback", "rollback_config"])
async def test_checkpoint_reopen_and_resume(config, action):
    flow = Orchestrator(InMemoryEventBus(), config=config)
    pending = await flow.heal.process(case(action))
    assert pending.status == "pending_approval"
    assert pending.heal_event.execution_result is None
    assert pending.change_event.event_type == EventType.CHANGE_REQUESTED
    flow.close()
    flow = Orchestrator(InMemoryEventBus(), config=config)
    try:
        assert flow.get_checkpoint(pending.incident_id).status == "pending_approval"
        with pytest.raises(ApprovalConflict):
            await flow.resume(pending.incident_id, **{**decision(pending), "digest": "0" * 64})
        results = await asyncio.gather(
            *[flow.resume(pending.incident_id, **decision(pending)) for _ in range(2)],
            return_exceptions=True,
        )
        assert sum(isinstance(r, ApprovalConflict) for r in results) == 1
        state = flow.get_checkpoint(pending.incident_id)
        assert state.status == "resolved" and state.heal_event.execution_result == "verified"
        assert state.change_event.approver == "oncall"
        assert flow.heal.executor.db.execute("select count(*) from attempts").fetchone()[0] == 1
    finally:
        flow.close()


@pytest.mark.asyncio
async def test_reject_and_stale_plan(flow):
    a, b, c = [await flow.heal.process(case("rollback")) for _ in range(3)]
    assert (await flow.resume(a.incident_id, **decision(a, False))).status == "rejected"
    assert (await flow.resume(b.incident_id, **decision(b))).status == "resolved"
    assert (await flow.resume(c.incident_id, **decision(c))).status == "stale"
    assert flow.heal.executor.snapshot("order-service", "release") == (2, 1)


@pytest.mark.asyncio
async def test_impact_change_blocks_execution(flow):
    pending = await flow.run()
    flow.topology.add_relationship("user-service", "order-service", "DEPENDS_ON")
    assert (await flow.resume(pending.incident_id, **decision(pending))).status == "stale"


@pytest.mark.asyncio
async def test_manual_review_and_preflight_block(flow):
    for s in [
        case("scale_up", "payment-service"),
        case("heap_dump"),
        case("profiling"),
        case("scale_up", "unknown"),
        case("rollback", confidence=0.2),
    ]:
        assert (await flow.heal.process(s)).status == "manual_review"
    with flow.heal.executor.transaction() as db:
        db.execute("insert into resources values ('order-service','replicas',10,0)")
    state = await flow.heal.process(case("scale_up"))
    assert state.status == "blocked" and not state.change_event
    assert state.heal_event.execution_result is None


@pytest.mark.asyncio
async def test_rollback_breaker_and_recovery(config):
    now = [10]
    sandbox = Sandbox(config.state_db, config, probe=lambda *args: False, clock=lambda: now[0])
    flow = Orchestrator(InMemoryEventBus(), config=config, executor=sandbox)

    async def attempt(service="order-service", action="scale_up"):
        s = await flow.heal.process(case(action, service))
        if s.status == "pending_approval":
            s = await flow.resume(s.incident_id, **decision(s))
        return s.status

    try:
        assert [await attempt() for _ in range(5)] == ["rolled_back"] * 5
        assert sandbox.snapshot("order-service", "replicas") == (2, 10)
        assert sandbox.failure_rate("order-service", "scale_up") == 1
        assert await attempt() == "circuit_open"
        assert await attempt(action="restart_pod") == "verification_failed"
        assert await attempt("api-gateway") == "rolled_back"
        now[0] += 61
        sandbox.probe = sandbox._readback
        assert await attempt() == "resolved"
        assert sandbox.snapshot("order-service", "replicas") == (3, 11)
    finally:
        flow.close()


@pytest.fixture
def api_replay(monkeypatch):
    monkeypatch.setattr("agents.rca_agent.HolmesClient", replay)


def test_api_authorization_and_restart(config, monkeypatch, api_replay):
    monkeypatch.setattr(settings, "state_db", config.state_db)
    monkeypatch.setattr(settings, "approval_token", None)
    prefix = "/api/v1/incidents"
    with TestClient(app) as client:
        assert client.get("/").json()["agents"] == ["monitor", "rca", "heal"]
        assert client.post(prefix + "/trigger", json={"metric_name": "cpu"}).status_code == 422
        assert client.post(prefix + "/trigger", json={"bad_field": 1}).status_code == 422
        s = client.post(prefix + "/trigger", json={}).json()
        assert s["status"] == "pending_approval"
        endpoint = prefix + "/" + s["incident_id"] + "/approval"
        data = {"approved": True, "reason": "ok", "digest": s["heal"]["plan_digest"]}
        assert client.post(endpoint, json=data).status_code == 503
    monkeypatch.setattr(settings, "approval_token", SecretStr("demo"))
    with TestClient(app) as client:
        assert client.post(endpoint, json=data).status_code == 403
        headers = {"Authorization": "Bearer demo"}
        assert client.post(endpoint, json=data, headers=headers).json()["status"] == "resolved"
        assert client.post(endpoint, json=data, headers=headers).status_code == 409
        assert client.get(prefix + "/" + s["incident_id"]).json()["heal"]["result"] == "verified"


def test_live_api_timer_flushes_without_next_sample(config, monkeypatch, api_replay):
    import time

    monkeypatch.setattr(settings, "state_db", config.state_db)
    monkeypatch.setattr(settings, "aggregation_seconds", 1)
    with TestClient(app) as client:
        url = "/api/v1/incidents"
        for x in [30] * 20 + [75]:
            response = client.post(
                url + "/trigger",
                json={
                    "metric_name": "cpu_usage_percent",
                    "metric_value": x,
                    "target_service": "order-service",
                    "trace_id": "t",
                },
            )
            assert response.status_code == 200
        case = response.json()
        assert case["status"] == "collecting"
        end = time.monotonic() + 6
        while time.monotonic() < end:
            result = client.get(url + "/" + case["incident_id"])
            if result.status_code == 200 and result.json()["status"] == "pending_approval":
                break
            time.sleep(0.1)
        assert result.status_code == 200
        assert result.json()["status"] == "pending_approval"
        assert result.json()["rca"]["evidence"][0]["trace_id"] == "t"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("choice", "expected"), [("approve", "resolved"), ("reject", "rejected"), ("rollback", "rolled_back")]
)
async def test_demo_metric_replay(tmp_path, choice, expected):
    from demo import run

    result = await run(tmp_path / "review.sqlite", choice)
    assert result.status == expected
    assert result.related_services == ["api-gateway", "order-service"]
    if choice == "rollback":
        assert result.audit[-1]["stage"] == "rollback"


def test_neo4j_snapshot_includes_isolated_services():
    from contextlib import nullcontext
    from types import SimpleNamespace

    from core.knowledge_graph import Neo4jKnowledgeGraph

    rows = [
        {"service": "gateway", "props": {}, "deps": ["orders"]},
        {"service": "orders", "props": {"recent_changes": ["deploy"]}, "deps": []},
        {"service": "standalone", "props": {}, "deps": []},
    ]
    neo = Neo4jKnowledgeGraph.__new__(Neo4jKnowledgeGraph)
    neo._driver = SimpleNamespace(session=lambda: nullcontext(SimpleNamespace(run=lambda query: rows)))
    graph = neo.snapshot()
    assert graph.compute_impact_score("orders") == 2 / 3
    assert graph.get_node("orders")["properties"]["recent_changes"] == ["deploy"]


@pytest.mark.asyncio
async def test_probe_exception_rolls_back_and_persists_history(config):
    def broken_probe(service, plan):
        raise TimeoutError("probe failed")

    sandbox = Sandbox(config.state_db, config, probe=broken_probe)
    flow = Orchestrator(InMemoryEventBus(), config=config, executor=sandbox)
    try:
        result = await flow.heal.process(case("scale_up"))
        assert result.status == "rolled_back"
    finally:
        flow.close()
    second = Orchestrator(InMemoryEventBus(), config=config)
    try:
        assert second.heal.executor.failure_rate("order-service", "scale_up") == 1
        new = await second.heal.process(case("scale_up"))
        assert new.status == "pending_approval"
        assert new.heal_event.risk_factors["history"] == 1
    finally:
        second.close()


@pytest.mark.asyncio
async def test_unverified_or_legacy_rca_cannot_execute(flow):
    for key in ("metadata", "evidence"):
        s = case("restart_pod")
        getattr(s.rca_event, key).clear()
        result = await flow.heal.process(s)
        assert result.status == "manual_review" and result.heal_event is None
    assert flow.heal.executor.db.execute("SELECT count(*) FROM attempts").fetchone() == (0,)


@pytest.mark.asyncio
async def test_threshold_change_blocks_resume(flow):
    pending = await flow.run()
    flow.heal.config.holmes_min_confidence = 0.99
    final = await flow.resume(pending.incident_id, **decision(pending))
    assert final.status == "stale"
    assert flow.heal.executor.db.execute("SELECT count(*) FROM attempts").fetchone() == (0,)


def test_weighted_risk_alone_can_require_manual_review():
    level, score, factors = RiskScorer.assess("order-service", "rollback", 0.19, 14, 1, 0.2)
    assert score > 0.5 and level == L2
    assert all(0 <= value <= 1 for value in factors.values())
    with pytest.raises(ValueError):
        RiskScorer.assess("orders", "rollback", -0.1, 14, 1, 0.2)


@pytest.mark.asyncio
@pytest.mark.parametrize("override,expected", [
    ({}, "resolved"), ({"service": "other"}, "rolled_back"),
    ({"observed_at": 99}, "rolled_back"), ({"observed_at": 101}, "rolled_back"),
    ({"requests": 0}, "rolled_back"), ({"error_rate": 0.03}, "rolled_back"),
    ({"p99_ms": 1100}, "rolled_back"), ({"p99_ms": "500"}, "rolled_back"),
    (None, "rolled_back"),
])
async def test_post_change_health(config, override, expected):
    import httpx

    def observe(request):
        assert request.url.params["service"] == "order-service"
        if override is None:
            raise httpx.ReadTimeout("unavailable")
        sample = {"service": "order-service", "observed_at": 100, "requests": 10, "error_rate": 0, "p99_ms": 100}
        return httpx.Response(200, json={**sample, **override})

    config = Settings(state_db=config.state_db, health_probe_url="http://probe.invalid/sample")
    sandbox = Sandbox(config.state_db, config, clock=lambda: 100)
    sandbox.probe.transport = httpx.MockTransport(observe)
    flow = Orchestrator(InMemoryEventBus(), config=config, executor=sandbox)
    try:
        result = await flow.heal.process(case("scale_up"))
        assert result.status == expected
        assert sandbox.snapshot("order-service", "replicas")[0] == (3 if expected == "resolved" else 2)
    finally:
        flow.close()
