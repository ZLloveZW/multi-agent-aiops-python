import asyncio
import json
from datetime import UTC, datetime

import httpx
import pytest
from agents.rca_agent import topology_context
from api import main
from config.settings import Settings
from core.event_bus import InMemoryEventBus
from core.holmes import HolmesClient
from core.knowledge_graph import create_demo_knowledge_graph
from core.orchestrator import Orchestrator
from fastapi.testclient import TestClient
from integration.replay import example
from models.events import AlertEvent, IncidentState, Severity
from pydantic import ValidationError


@pytest.fixture
def cfg(tmp_path):
    return Settings(
        state_db=str(tmp_path / "test.sqlite"),
        holmes_url="https://holmes.invalid/proxy/",
        holmes_api_key="not-a-live-token",
        holmes_model="local-model",
        holmes_min_confidence=0.7,
    )


def make_flow(cfg, handler):
    return Orchestrator(
        InMemoryEventBus(), config=cfg, holmes=HolmesClient(cfg, transport=httpx.MockTransport(handler))
    )


def alert(service, metric):
    return AlertEvent(
        alert_name="anomaly_" + metric,
        metric_name=metric,
        source="metrics",
        severity=Severity.HIGH,
        target_service=service,
        trace_id="checkout",
        metric_value=95,
        timestamp=datetime(2026, 1, 1, tzinfo=UTC),
        votes={"ewma": True, "3-sigma": True},
        labels={"namespace": "checkout", "token": "sensitive-marker"},
    )


@pytest.mark.asyncio
async def test_http_contract_and_silent_dependency(cfg):
    requests = []

    def investigate(request):
        assert request.url == "https://holmes.invalid/proxy/api/chat"
        assert request.headers["X-API-Key"] == "not-a-live-token"
        payload = json.loads(request.content)
        assert payload["stream"] is False and payload["enable_tool_approval"] is False
        assert payload["model"] == "local-model"
        assert payload["response_format"]["json_schema"]["strict"] is True
        assert "sensitive-marker" not in payload["ask"] and "not-a-live-token" not in payload["ask"]
        ctx = json.loads(payload["ask"])
        assert "mysql-primary" in [c["service"] for c in ctx["candidates"]]
        requests.append(ctx)
        res = example()
        report = json.loads(res["analysis"])
        quote = "mysql-primary: 100% connections in use"
        report.update(target_service="mysql-primary", root_cause="主库连接耗尽", action="restart_pod")
        report["evidence"][0]["quote"] = quote
        res["tool_calls"][0]["result"]["data"] = quote
        res["analysis"] = json.dumps(report)
        res["conversation_history"] = [{"content": "do-not-persist-transcript"}]
        return httpx.Response(200, json=res)

    f = make_flow(cfg, investigate)
    try:
        gateway = alert("api-gateway", "p99_latency_ms")
        cpu = alert("order-service", "cpu_usage_percent")
        rate = alert("order-service", "error_rate")
        for seq in ([cpu, rate], [rate, cpu]):
            s = IncidentState(alert_event=gateway, alerts=[gateway, *seq])
            result = await f._investigate(s)
            assert result.rca_event.target_service == "mysql-primary"
            assert result.rca_event.affected_services == ["api-gateway", "order-service"]
            assert result.rca_event.evidence[-1]["tool_call_id"] == "call_release"
            assert result.status == "manual_review" and result.heal_event.heal_level.value == "L2"
            assert "do-not-persist-transcript" not in result.model_dump_json()
        assert len(requests) == 2 and requests[0]["alerts"] == requests[1]["alerts"]
        assert [a["name"] for a in requests[0]["alerts"]] == [
            "p99_latency_ms",
            "cpu_usage_percent",
            "error_rate",
        ]
    finally:
        f.close()


def test_dependency_depth_and_cycle():
    graph = create_demo_knowledge_graph()
    graph.add_relationship("payment-service", "order-service", "DEPENDS_ON")
    assert "mysql-primary" not in {c["service"] for c in topology_context(graph, ["order-service"], 1)}
    found = topology_context(graph, ["payment-service", "inventory-service"], 3)
    assert next(c["coverage"] for c in found if c["service"] == "mysql-primary") == 2


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "failure,reason",
    [
        ("unset", "holmes_not_configured"),
        ("timeout", "holmes_timeout"),
        ("unavailable", "holmes_unavailable"),
        ("401", "holmes_http_401"),
        ("503", "holmes_http_503"),
        ("invalid", "invalid_response"),
        ("partial", "invalid_response"),
        ("pending", "tool_approval_required"),
        ("inconclusive", "inconclusive"),
        ("low", "low_confidence"),
        ("unsupported", "invalid_diagnosis"),
        ("unknown", "out_of_scope_target"),
        ("no_action", "no_playbook"),
        ("none", "missing_tool_evidence"),
        ("fake", "unverified_tool_evidence"),
        ("tool_error", "unverified_tool_evidence"),
        ("unrelated", "target_not_in_evidence"),
        ("planning", "unverified_tool_evidence"),
        ("duplicate", "ambiguous_tool_record"),
        ("nan", "invalid_response"),
        ("oversize", "response_too_large"),
    ],
)
async def test_fail_closed(cfg, failure, reason):
    if failure == "unset":
        cfg.holmes_url = None

    def handle(req):
        if failure == "timeout":
            raise httpx.ReadTimeout("secret")
        if failure == "unavailable":
            raise httpx.ConnectError("secret")
        if failure.isnumeric():
            return httpx.Response(int(failure), text="secret")
        if failure == "oversize":
            return httpx.Response(200, content=b"x" * (HolmesClient.MAX_BYTES + 1))
        if failure == "invalid":
            return httpx.Response(200, json={"analysis": "looks like a deployment"})
        data = example()
        answer = json.loads(data["analysis"])
        call = data["tool_calls"][0]
        if failure == "partial":
            del answer["evidence"]
        if failure == "pending":
            data["pending_approvals"] = [{"tool_name": "bash"}]
        if failure == "inconclusive":
            answer["status"] = "inconclusive"
        if failure == "low":
            answer["confidence"] = 0.3
        if failure == "nan":
            answer["confidence"] = float("nan")
        if failure == "unknown":
            answer["target_service"] = "unrelated"
        if failure == "unsupported":
            answer["action"] = "arbitrary command"
        if failure == "no_action":
            answer["action"] = "none"
        if failure == "none":
            data["tool_calls"] = []
        if failure == "fake":
            answer["evidence"][0]["quote"] = "order-service fake quote"
        if failure == "tool_error":
            call["result"]["status"] = "error"
        if failure == "unrelated":
            answer["target_service"] = "payment-service"
        if failure == "planning":
            call["tool_name"] = "TodoWrite"
        if failure == "duplicate":
            data["tool_calls"].append(call)
        data["analysis"] = json.dumps(answer)
        return httpx.Response(200, json=data)

    flow = make_flow(cfg, handle)
    try:
        s = await flow.run()
        assert s.status == "manual_review" and s.heal_event is None
        assert not s.rca_event.suggested_actions
        assert s.rca_event.metadata["reason"] == reason
        assert "secret" not in flow.get_checkpoint(s.incident_id).model_dump_json()
        assert flow.heal.executor.db.execute("SELECT count(*) FROM attempts").fetchone() == (0,)
    finally:
        flow.close()


@pytest.mark.asyncio
async def test_slow_investigation_does_not_block_ingestion(cfg):
    requested, release = asyncio.Event(), asyncio.Event()

    async def hold(request):
        requested.set()
        await release.wait()
        return httpx.Response(200, json=example())

    f = make_flow(cfg, hold)
    first = asyncio.create_task(f.run())
    try:
        await asyncio.wait_for(requested.wait(), timeout=2)
        other = await asyncio.wait_for(
            f.run(
                metadata={
                    "metric_data": {"service": "other", "metric_name": "cpu_usage_percent", "value": 31}
                }
            ),
            timeout=1,
        )
        assert other.status == "warming_up"
        assert len(f.investigating) == 1
    finally:
        release.set()
        completed = await first
        f.close()
    assert completed.status == "pending_approval"


def test_reject_url_containing_credentials():
    with pytest.raises(ValidationError):
        Settings(holmes_url="https://user:pass@holmes.invalid/")


@pytest.mark.asyncio
@pytest.mark.parametrize("wrapped,query_only", [(True, False), (False, False), (True, True)])
async def test_prometheus_evidence_excludes_model_query(cfg, wrapped, query_only):
    def handle(req):
        data = example()
        report = json.loads(data["analysis"])
        observation = {"metric": {"service": "order-service"}, "value": [1767225600, "95"]}
        prom = {
            "status": "success",
            "query": "order-service fabricated CPU",
            "data": {"result": [observation]},
        }
        call = data["tool_calls"][0]
        call["tool_name"] = "execute_prometheus_instant_query"
        call["result"]["data"] = json.dumps(prom) if wrapped else prom
        report["evidence"][0]["quote"] = (
            prom["query"] if query_only else json.dumps(observation, separators=(",", ":"))
        )
        data["analysis"] = json.dumps(report)
        return httpx.Response(200, json=data)

    f = make_flow(cfg, handle)
    try:
        s = await f.run()
        if query_only:
            assert s.rca_event.metadata["reason"] == "unverified_tool_evidence"
            assert s.status == "manual_review" and s.heal_event is None
        else:
            assert s.status == "pending_approval"
    finally:
        f.close()


def test_api_does_not_use_demo_response_when_unconfigured(cfg, monkeypatch):
    cfg.holmes_url = None
    cfg.use_neo4j = False
    monkeypatch.setattr(main, "settings", cfg)
    prefix = "/api/v1/incidents"
    with TestClient(main.app) as client:
        assert client.get("/").json()["holmes_configured"] is False
        s = client.post(prefix + "/trigger", json={}).raise_for_status().json()
        assert s["status"] == "manual_review" and s["heal"] is None
        assert s["rca"]["metadata"]["reason"] == "holmes_not_configured"
    with TestClient(main.app) as client:
        stored = client.get(prefix + "/" + s["incident_id"]).raise_for_status().json()
        assert stored["status"] == "manual_review" and not stored["rca"]["suggested_actions"]


@pytest.mark.asyncio
@pytest.mark.parametrize("log,claim,block", [
    ("order-service v3 CPU=41%, v2 CPU=41%", "v3 CPU=95%, v2 CPU=41%", True),
    ("order-service v3 CPU=95%, v2 CPU=41%", "v3 CPU=95%, v2 CPU=41%", False),
    ("order-service no regression", "version regression", True),
    ("order-service no regression", "no regression", False),
])
async def test_contradictory_quote_stops_auto_heal(cfg, log, claim, block):
    res = example()
    answer = json.loads(res["analysis"])
    answer.update(root_cause=claim, action="scale_up")
    answer["evidence"][0]["quote"] = log
    res["analysis"] = json.dumps(answer)
    res["tool_calls"][0]["result"]["data"] = log
    flow = make_flow(cfg, lambda _: httpx.Response(200, json=res))
    try:
        case = await flow.run()
        if block:
            assert case.status == "manual_review" and case.heal_event is None
            assert case.rca_event.metadata["reason"] == "contradictory_evidence"
            assert not case.rca_event.suggested_actions
            assert flow.heal.executor.snapshot("order-service", "replicas") == (2, 0)
        else:
            assert case.status == "resolved"
    finally:
        flow.close()


@pytest.mark.parametrize("service,release,value,conflict", [
    ("order-service", "v3", "41", True),
    ("order-service", "v2", "41", False),
    ("other", "v3", "41", False),
    ("order-service", "v3", "94.5", False),
])
def test_uncited_metric_is_scoped_by_service_and_version(service, release, value, conflict):
    from core.evidence import check_consistency
    from core.holmes import Diagnosis, InvestigationError

    report = Diagnosis.model_validate_json(example()["analysis"])
    report.root_cause = "v3 CPU=95%"
    row = {"metric": {"service": service, "release": release, "__name__": "cpu_usage_percent"},
           "value": [1, value]}
    calls = [{"tool_name": "mcp__ops_metric", "result": {"status": "success", "data": json.dumps([row])}}]
    if conflict:
        with pytest.raises(InvestigationError, match="contradictory_evidence"):
            check_consistency(report, calls)
    else:
        check_consistency(report, calls)
