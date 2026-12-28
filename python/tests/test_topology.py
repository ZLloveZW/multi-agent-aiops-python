import json
import sqlite3
from contextlib import closing

import pytest
from config.settings import Settings
from core.event_bus import InMemoryEventBus
from core.orchestrator import Orchestrator
from core.topology import HOUR, snapshot
from integration.replay import replay

T = 1700000000


def attrs(**kwargs):
    return {"attributes": [{"key": k, "value": {"stringValue": v}} for k, v in kwargs.items()]}


def group(service, kind, t=T, trace=1, sid=1, parent=0, **kwargs):
    span = dict(
        traceId=f"{trace:032x}",
        spanId=f"{sid:016x}",
        kind=kind,
        parentSpanId=f"{parent:016x}",
        endTimeUnixNano=str(int(t) * 10**9),
        **attrs(**kwargs),
    )
    return {"resource": attrs(**{"service.name": service}), "scopeSpans": [{"spans": [span]}]}


@pytest.fixture
def cfg(tmp_path):
    (tmp_path / "cmdb.json").write_text(json.dumps({"gw": {"dependencies": ["orders"]}}))
    return Settings(topology_dir=tmp_path, state_db=str(tmp_path / "state.sqlite"), use_neo4j=False)


def update(cfg, now, *groups, healthy=True):
    (cfg.topology_dir / "traces.json").write_text(json.dumps({"resourceSpans": groups}))
    (cfg.topology_dir / "collector.json").write_text(json.dumps({"timestamp": now, "healthy": healthy}))
    return snapshot(cfg, now)


def test_split_batches_and_distinct_traces(cfg):
    update(cfg, T, group("orders", 3), group("other", 3, trace=2))
    graph = update(
        cfg,
        T + 1,
        group("pay", 2, sid=2, parent=1),
        group("orders", 3, sid=3, **{"db.system.name": "redis", "server.address": "cache"}),
    )
    assert set(graph.get_dependencies("orders")) == {"pay", "cache"}
    assert graph.reachable("pay", upstream=True) == ["pay", "orders", "gw"]
    assert "other" not in graph.services()


def test_ttl_pauses_soft_deletes_and_reactivates(cfg):
    client, server = group("orders", 3), group("pay", 2, sid=2, parent=1)
    update(cfg, T, client, server)
    for h in range(24, 80):
        t = T + h * HOUR
        graph = update(cfg, t, group("orders", 1, t, trace=h), healthy=False)
        assert "pay" in graph.services()
    for h in range(80, 135):
        graph = update(cfg, T + h * HOUR)
        assert "pay" in graph.services()
    for h in range(135, 183):
        t = T + h * HOUR
        graph = update(cfg, t, group("orders", 1, t, trace=h))
        assert graph.get_dependencies("orders") == ["pay"]
    t += HOUR
    graph = update(cfg, t, group("orders", 1, t, trace=183))
    assert graph.get_dependencies("orders") == [] and graph.get_dependencies("gw") == ["orders"]
    with closing(sqlite3.connect(cfg.topology_dir / "topology.sqlite")) as db:
        assert db.execute("SELECT state,first_seen FROM edge").fetchone() == ("expired", T)
    assert not update(cfg, t, client, server).get_dependencies("orders")
    graph = update(cfg, t, group("orders", 3, t, trace=184), group("pay", 2, t, trace=184, sid=2, parent=1))
    assert graph.get_dependencies("orders") == ["pay"]


@pytest.mark.asyncio
async def test_new_caller_invalidates_pending_approval(cfg):
    names = ["order-service"] + [f"other{i}" for i in range(9)]
    inventory = {name: {} for name in names}
    path = cfg.topology_dir / "cmdb.json"
    path.write_text(json.dumps(inventory))
    flow = Orchestrator(InMemoryEventBus(), snapshot(cfg, T), cfg, holmes=replay(cfg))
    try:
        case = await flow.run()
        assert case.status == "pending_approval"
        inventory["other1"] = {"dependencies": ["order-service"]}
        path.write_text(json.dumps(inventory))
        await flow.replace_topology(snapshot(cfg, T))
        assert flow.monitor.topology is flow.rca.topology is flow.heal.topology
        result = await flow.resume(
            case.incident_id,
            approved=True,
            actor="ops",
            digest=case.heal_event.plan_digest,
            reason="reviewed",
        )
        assert result.status == "stale"
        assert flow.heal.executor.snapshot("order-service", "release") == (3, 0)
    finally:
        flow.close()


def test_api_refresh_and_invalid_snapshot_keep_last_good_graph(cfg, monkeypatch):
    import time

    from api import main
    from fastapi.testclient import TestClient

    monkeypatch.setattr(main.settings, "topology_dir", cfg.topology_dir)
    monkeypatch.setattr(main.settings, "topology_poll_seconds", 0.05)
    monkeypatch.setattr(main.settings, "state_db", cfg.state_db)
    monkeypatch.setattr(main.settings, "use_neo4j", False)
    path = cfg.topology_dir / "cmdb.json"
    with TestClient(main.app) as client:
        assert "gw" in client.get("/api/v1/topology").json()["nodes"]
        path.write_text(json.dumps({"edge": {"dependencies": ["orders"]}}))
        for _ in range(100):
            if "edge" in client.get("/api/v1/topology").json()["nodes"]:
                break
            time.sleep(0.02)
        assert main.orchestrator.heal.topology.get_dependencies("edge") == ["orders"]
        path.write_text("broken")
        time.sleep(0.15)
        assert "edge" in client.get("/api/v1/topology").json()["nodes"]
