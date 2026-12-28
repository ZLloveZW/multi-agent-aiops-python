"""Exercise the console, integration boundaries, polling and graph publishing offline."""

import json
import time
from unittest.mock import MagicMock

import httpx
import pytest
from api import main
from config.settings import Settings
from core.event_bus import InMemoryEventBus
from core.knowledge_graph import InMemoryKnowledgeGraph
from core.orchestrator import Orchestrator
from core.telemetry import Telemetry
from fastapi.testclient import TestClient
from integration import neo4j_mirror
from integration.prometheus_source import PrometheusSource
from prometheus_client import generate_latest
from prometheus_client.parser import text_string_to_metric_families
from pydantic import ValidationError


@pytest.fixture
def config(tmp_path):
    return Settings(_env_file=None, state_db=str(tmp_path / "test.sqlite"), approval_token="test-token")


def test_monitoring_console_and_metrics(config, monkeypatch):
    monkeypatch.setattr(main, "settings", config)
    with TestClient(main.app) as client:
        assert client.get("/").json()["console"] == "/console/"
        assert client.get("/console/").status_code == 200
        assert client.get("/console/console.js").status_code == 200
        assert client.get("/console/console.css").status_code == 200
        topology = client.get("/api/v1/topology").json()
        assert "order-service" in topology["services"]
        assert "node-1" not in topology["services"]
        assert sum(topology["node_types"].values()) == topology["total_nodes"]
        assert len(topology["dependencies"]) == 15
        assert client.get("/api/v1/incidents").json()["total"] == 0
        body = {"metric_name": "cpu", "metric_value": 41, "target_service": "sensitive-name"}
        client.post("/api/v1/incidents/trigger", json=body).raise_for_status()
        result = client.get("/metrics")
        assert result.status_code == 200
        assert "text/plain" in result.headers["content-type"]
        assert "sensitive-name" not in result.text and "test-token" not in result.text
        samples = [s for group in text_string_to_metric_families(result.text) for s in group.samples]
        assert any(s.name == "aiops_baselines" and s.value == 1 for s in samples)
        assert any(
            s.name == "aiops_agent_processed_total" and s.labels["agent"] == "monitor" and s.value == 1
            for s in samples
        )
    with TestClient(main.app) as client:
        assert "aiops_baselines 0.0" in client.get("/metrics").text


@pytest.mark.parametrize("approved,final", [(True, "resolved"), (False, "rejected")])
def test_seed_is_explicit_only_once_and_never_a_fallback(config, monkeypatch, approved, final):
    config.seed_demo = True
    monkeypatch.setattr(main, "settings", config)
    url = "/api/v1/incidents"
    with TestClient(main.app) as client:
        (case,) = client.get(url).json()["incidents"]
        assert case["replay"] and case["status"] == "pending_approval"
        meta = case["rca"]["metadata"]
        assert all(set(c) == {"coverage", "service"} for c in meta["candidates"])
        assert meta["tool_steps"] == [{"name": "read_release_comparison", "success": True}]
    with TestClient(main.app) as client:
        assert client.get(url).json()["total"] == 1
        endpoint = url + "/" + case["incident_id"] + "/approval"
        request = {"approved": approved, "digest": case["heal"]["plan_digest"], "reason": "Reviewed"}
        assert client.post(endpoint, json=request).status_code == 403
        auth = {"Authorization": "Bearer test-token"}
        assert client.post(endpoint, json=request, headers=auth).json()["status"] == final
        assert client.post(endpoint, json=request, headers=auth).status_code == 409
        live = client.post(url + "/trigger", json={}).json()
        assert not live["replay"] and live["status"] == "manual_review"


@pytest.mark.parametrize(
    "opts",
    [
        {"prometheus_metrics": ["cpu", "cpu"]},
        {"prometheus_metrics": ["sum(cpu)"]},
        {"prometheus_url": "http://user:password@monitor/"},
        {"seed_demo": True, "prometheus_metrics": ["cpu"]},
        {"seed_demo": True, "holmes_url": "http://localhost:5050"},
        {"neo4j_publish": True},
        {"neo4j_scope": "a b"},
        {"monitor_check_interval": 0},
    ],
)
def test_invalid_source_settings(opts):
    with pytest.raises(ValidationError):
        Settings(_env_file=None, **opts)


def matrix(rows):
    return httpx.Response(
        200, json={"status": "success", "data": {"resultType": "matrix", "result": rows}}
    )


@pytest.mark.asyncio
async def test_polling_overlap_staleness_and_failure_isolation(config):
    config.prometheus_metrics = ["broken", "cpu_usage_percent"]
    now = int(time.time())
    flow = Orchestrator(InMemoryEventBus(), config=config)
    stats = Telemetry(flow)
    poller = PrometheusSource(config, flow, stats)

    def respond(request):
        assert request.url.path == "/api/v1/query"
        if request.url.params["query"].startswith("broken"):
            return httpx.Response(503)
        assert request.url.params["query"] == 'cpu_usage_percent{service!=""}[60s]'
        return matrix(
            [
                {
                    "metric": {"service": "order-service", "pod": "a", "token": "private"},
                    "values": [[now, "95"], [now - 1000, "60"], [now + 100, "50"], [now, "NaN"]]
                    + [[now - i, "41"] for i in range(1, 21)],
                },
                {"metric": {}, "values": [[now, "95"]]},
            ]
        )

    try:
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            await poller.poll(client)
            await poller.poll(client)
        (case,) = flow.monitor.pending.values()
        assert case.alert_event.occurrences == 1
        assert case.alert_event.labels == {"pod": "a"}
        assert case.alert_event.source == "prometheus"
        assert "observed_at" in case.alert_event.metadata
        result = generate_latest(stats.registry).decode()
        assert 'aiops_prometheus_samples_total{result="accepted"} 21.0' in result
        assert 'aiops_prometheus_samples_total{result="duplicate"} 21.0' in result
        assert 'aiops_integration_errors_total{integration="prometheus"} 2.0' in result
    finally:
        flow.close()


@pytest.mark.asyncio
async def test_no_ambiguous_series_or_redirects(config):
    config.prometheus_metrics = ["cpu"]
    flow = Orchestrator(InMemoryEventBus(), config=config)
    stats = Telemetry(flow)
    poller = PrometheusSource(config, flow, stats)
    now = time.time()
    try:
        rows = [{"metric": {"service": "order", "other": v}, "values": [[now, "44"]]} for v in ("a", "b")]
        with pytest.raises(ValueError, match="Ambiguous"):
            poller.parse("cpu", rows, now)
        async with httpx.AsyncClient(
            transport=httpx.MockTransport(
                lambda request: httpx.Response(302, headers={"location": "http://unused.invalid"})
            )
        ) as client:
            await poller.poll(client)
        assert not flow.monitor.history
    finally:
        flow.close()


def test_mirror_is_scoped_and_atomic(config, monkeypatch, tmp_path):
    factory = MagicMock()
    monkeypatch.setattr(neo4j_mirror.GraphDatabase, "driver", factory)
    graph = InMemoryKnowledgeGraph()
    graph.add_node("api", "service", {"sensitive": "private"})
    graph.add_node("db", "service")
    graph.add_relationship("api", "db", "DEPENDS_ON", {"source": "trace", "state": "suspect"})
    neo4j_mirror.publish(config, graph)
    factory.assert_not_called()
    config.topology_dir, config.neo4j_publish = tmp_path, True
    session = factory.return_value.__enter__.return_value.session.return_value.__enter__.return_value
    tx = MagicMock()
    session.execute_write.side_effect = lambda fn, *args: fn(tx, *args)
    neo4j_mirror.publish(config, graph)
    session.execute_write.assert_called_once()
    assert len(tx.run.call_args_list) == 5
    for call in tx.run.call_args_list:
        assert "DELETE" not in call.args[0] and ":Service" not in call.args[0]
        assert call.kwargs["scope"] == config.neo4j_scope
        assert "private" not in str(call.kwargs)
    assert tx.run.call_args_list[2].kwargs["edges"][0]["state"] == "suspect"
    with pytest.raises(ValueError, match="empty"):
        neo4j_mirror.publish(config, InMemoryKnowledgeGraph())


def test_background_mirror_failures_do_not_discard_graph(config, monkeypatch, tmp_path):
    (tmp_path / "cmdb.json").write_text(json.dumps({"app": {"dependencies": ["db"]}}))
    config.topology_dir, config.neo4j_publish = tmp_path, True
    config.topology_poll_seconds = 0.05
    monkeypatch.setattr(main, "settings", config)
    failed = MagicMock(side_effect=ValueError("test"))
    monkeypatch.setattr(main, "publish", failed)
    with TestClient(main.app) as client:
        for _ in range(100):
            if failed.call_count > 1:
                break
            time.sleep(0.02)
        assert failed.call_count >= 2
        assert client.get("/api/v1/topology").json()["services"] == ["app", "db"]
        assert (
            'aiops_integration_errors_total{integration="neo4j_publish"}' in client.get("/metrics").text
        )


def test_scheduled_http_poll_warms_baseline_then_creates_event(config, monkeypatch):
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    from threading import Thread
    from urllib.parse import parse_qs, urlsplit

    from pydantic import AnyHttpUrl, SecretStr

    calls = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            req = urlsplit(self.path)
            calls.append((req.path, parse_qs(req.query)["query"][0], self.headers.get("Authorization")))
            now = time.time()
            body = matrix(
                [
                    {
                        "metric": {"__name__": "cpu_usage_percent", "service": "order-service"},
                        "values": [[now - i / 25, "41"] for i in range(20, 0, -1)] + [[now, "96"]],
                    }
                ]
            ).content
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            config.prometheus_url = AnyHttpUrl(f"http://127.0.0.1:{server.server_port}")
            config.prometheus_token = SecretStr("local-source")
            config.prometheus_metrics = ["cpu_usage_percent"]
            monkeypatch.setattr(main, "settings", config)
            with TestClient(main.app) as client:
                for _ in range(150):
                    cases = client.get("/api/v1/incidents").json()["incidents"]
                    if cases:
                        break
                    time.sleep(0.04)
                assert calls == [
                    ("/api/v1/query", 'cpu_usage_percent{service!=""}[60s]', "Bearer local-source")
                ]
                assert cases[0]["status"] == "collecting"
                assert cases[0]["alert"]["value"] == 96
                assert cases[0]["alerts"][0]["source"] == "prometheus"
                assert "local-source" not in client.get("/metrics").text
        finally:
            server.shutdown()
            thread.join()


def test_pending_approval_is_not_buried_under_recent_events(config):
    from models.events import IncidentState

    flow = Orchestrator(InMemoryEventBus(), config=config)
    try:
        cases = [IncidentState(status="pending_approval")] + [
            IncidentState(status="resolved") for _ in range(55)
        ]
        with flow.heal._db as db:
            db.executemany(
                "INSERT INTO incidents VALUES(?,?)", [(s.incident_id, s.model_dump_json()) for s in cases]
            )
        listed = flow.heal.latest()
        assert len(listed) == 51 and listed[-1].incident_id == cases[0].incident_id
    finally:
        flow.close()
