"""FastAPI 入口。使用一个 worker 维护服务内的基线与收集窗口。"""

import asyncio
import logging
import secrets
from contextlib import asynccontextmanager
from pathlib import Path

from agents.heal_agent import ApprovalConflict
from config.settings import settings
from core.clock import utcnow
from core.event_bus import InMemoryEventBus
from core.knowledge_graph import create_demo_knowledge_graph
from core.orchestrator import Orchestrator
from core.telemetry import Telemetry
from core.topology import snapshot
from fastapi import FastAPI, Header, HTTPException, Response
from fastapi.staticfiles import StaticFiles
from integration.neo4j_mirror import publish
from integration.prometheus_source import PrometheusSource
from models.time_series import EnsembleDetector, generate_demo_metrics
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest
from pydantic import BaseModel, Field, FiniteFloat, StrictBool, model_validator

event_bus = InMemoryEventBus()
orchestrator = None
knowledge_graph = None
logger = logging.getLogger(__name__)


async def collect_due(flow, done):
    while not done.is_set():
        try:
            await asyncio.wait_for(done.wait(), timeout=0.5)
        except TimeoutError:
            try:
                await flow.flush()
            except Exception:
                logger.exception("failed to finalize alert window")


async def refresh_topology(flow, done, telemetry):
    global knowledge_graph
    while not done.is_set():
        if settings.neo4j_publish:
            try:
                await asyncio.to_thread(publish, settings, knowledge_graph)
                telemetry.success.labels("neo4j_publish").set_to_current_time()
            except Exception as exc:
                telemetry.errors.labels("neo4j_publish").inc()
                logger.warning("Topology mirror failed (%s)", type(exc).__name__)
        while not done.is_set():
            try:
                await asyncio.wait_for(done.wait(), timeout=settings.topology_poll_seconds)
            except TimeoutError:
                try:
                    graph = await asyncio.to_thread(snapshot, settings)
                    await flow.replace_topology(graph)
                    knowledge_graph = graph
                    telemetry.success.labels("topology_refresh").set_to_current_time()
                    break
                except Exception:
                    telemetry.errors.labels("topology_refresh").inc()
                    logger.exception("Keeping the last valid topology after a refresh failure")


@asynccontextmanager
async def lifespan(app: FastAPI):
    global orchestrator, knowledge_graph
    dynamic = settings.use_neo4j or settings.topology_dir is not None
    knowledge_graph = await asyncio.to_thread(snapshot, settings) if dynamic else create_demo_knowledge_graph()
    # An explicit sandbox can be seeded once. Never replace the live RCA client with a fixture.
    if settings.seed_demo and not Path(settings.state_db).exists():
        from demo import run
        await run(Path(settings.state_db), "pending", config=settings)
    await event_bus.start()
    orchestrator = Orchestrator(event_bus, knowledge_graph, settings)
    telemetry = app.state.telemetry = Telemetry(orchestrator)
    done = asyncio.Event()
    tasks = [asyncio.create_task(collect_due(orchestrator, done))]
    if dynamic:
        telemetry.success.labels("topology_refresh").set_to_current_time()
        tasks.append(asyncio.create_task(refresh_topology(orchestrator, done, telemetry)))
    if settings.prometheus_metrics:
        poller = PrometheusSource(settings, orchestrator, telemetry)
        tasks.append(asyncio.create_task(poller.run(done)))
    try:
        yield
    finally:
        done.set()
        await asyncio.gather(*tasks)
        orchestrator.close()
        await event_bus.stop()


app = FastAPI(title="AIOps", version="2.1.0", lifespan=lifespan)
app.mount("/console", StaticFiles(directory=Path(__file__).with_name("console"), html=True), name="console")


@app.get("/metrics", include_in_schema=False)
async def metrics():
    return Response(generate_latest(app.state.telemetry.registry), headers={"Content-Type": CONTENT_TYPE_LATEST})


class TriggerRequest(BaseModel, extra="forbid"):
    metric_name: str | None = Field(default=None, min_length=1, max_length=128)
    metric_value: FiniteFloat | None = None
    target_service: str | None = Field(default=None, min_length=1, max_length=128)
    labels: dict[str, str] = Field(default_factory=dict)
    trace_id: str | None = Field(default=None, min_length=1, max_length=256)

    @model_validator(mode="after")
    def complete(self):
        if self.model_fields_set and (
            not self.metric_name or self.metric_value is None or not self.target_service
        ):
            raise ValueError("metric_name, metric_value and target_service are required together")
        if self.trace_id and self.labels.get("trace_id", self.trace_id) != self.trace_id:
            raise ValueError("conflicting trace IDs")
        return self


class Decision(BaseModel, extra="forbid"):
    approved: StrictBool
    digest: str = Field(pattern="^[a-f0-9]{64}$")
    reason: str = Field(min_length=1, max_length=512)


class MetricDataRequest(BaseModel):
    values: list[FiniteFloat] = Field(max_length=10000)
    current_value: FiniteFloat


def present(state):
    h, c, a = state.heal_event, state.change_event, state.alert_event
    return {
        "incident_id": state.incident_id,
        "created_at": state.created_at,
        "status": state.status,
        "mode": "sandbox",
        "replay": state.metadata.get("replay", False),
        "alert": (
            {
                "name": a.alert_name,
                "severity": a.severity,
                "service": a.target_service,
                "metric": a.metric_name,
                "value": a.metric_value,
            }
            if a
            else None
        ),
        "alerts": state.alerts,
        "related_services": state.related_services,
        "rca": state.rca_event,
        "heal": (
            {
                **h.model_dump(),
                "level": h.heal_level,
                "action": h.action_type,
                "dry_run": h.dry_run_result,
                "result": h.execution_result,
            }
            if h
            else None
        ),
        "change": ({**c.model_dump(), "status": c.approval_status} if c else None),
        "audit": state.audit,
        "workflow": orchestrator.get_workflow_status(),
    }


@app.get("/")
async def root():
    return {
        "service": "Multi-Agent AIOps System",
        "version": app.version,
        "agents": ["monitor", "rca", "heal"],
        "console": "/console/",
        "approval_configured": bool(settings.approval_token),
        "prometheus_polling": bool(settings.prometheus_metrics),
        "neo4j_publishing": settings.neo4j_publish,
        "rca_backend": "holmesgpt",
        "rca_transport": settings.rca_transport,
        "holmes_configured": settings.rca_transport in ("local", "http"),
        "mode": "sandbox",
        "status": "running",
    }


@app.post("/api/v1/incidents/trigger")
async def trigger_incident(request: TriggerRequest):
    metadata = {}
    if request.metric_name:
        metadata["metric_data"] = {
            "metric_name": request.metric_name,
            "value": request.metric_value,
            "service": request.target_service,
            "labels": request.labels,
            "trace_id": request.trace_id,
        }
    return present(await orchestrator.run(metadata=metadata))


@app.get("/api/v1/incidents")
async def list_incidents():
    async with orchestrator.lock:
        saved = await asyncio.to_thread(orchestrator.heal.latest)
        items = list(
            {
                s.incident_id: s
                for s in [
                    *orchestrator.monitor.pending.values(),
                    *orchestrator.monitor.recovered.values(),
                    *orchestrator.investigating.values(),
                    *saved,
                ]
            }.values()
        )
    return {"total": len(items), "incidents": [present(x) for x in items]}


@app.get("/api/v1/incidents/{incident_id}")
async def get_incident(incident_id: str):
    async with orchestrator.lock:
        state = await asyncio.to_thread(orchestrator.get_checkpoint, incident_id)
    if not state:
        raise HTTPException(404, "Incident not found")
    return present(state)


@app.post("/api/v1/incidents/{incident_id}/approval")
async def approve(incident_id: str, request: Decision, authorization: str = Header("")):
    token = settings.approval_token
    if not token or not token.get_secret_value():
        raise HTTPException(503, "Configure AIOPS_APPROVAL_TOKEN to enable approval")
    expected = "Bearer " + token.get_secret_value()
    if not secrets.compare_digest(authorization.encode(), expected.encode()):
        raise HTTPException(403, "Invalid approval token")
    try:
        state = await orchestrator.resume(incident_id, actor="oncall", **request.model_dump())
    except ApprovalConflict as exc:
        raise HTTPException(409, str(exc)) from exc
    return present(state)


@app.get("/api/v1/topology")
async def get_topology():
    """查看知识图谱服务拓扑"""
    if not knowledge_graph:
        raise HTTPException(status_code=503, detail="Knowledge graph not initialized")

    return knowledge_graph.get_topology_summary()


@app.get("/api/v1/topology/{service}/dependencies")
async def get_service_dependencies(service: str):
    """查看某服务的依赖链"""
    if not knowledge_graph:
        raise HTTPException(status_code=503, detail="Knowledge graph not initialized")

    deps = knowledge_graph.get_dependencies(service)
    dependents = knowledge_graph.get_dependents(service)
    impact = knowledge_graph.compute_impact_score(service)
    paths = knowledge_graph.bfs_trace(service)

    return {
        "service": service,
        "direct_dependencies": deps,
        "depended_by": dependents,
        "impact_score": round(impact, 3),
        "dependency_paths": paths[:10],
    }


@app.post("/api/v1/anomaly/detect")
def detect_anomaly(request: MetricDataRequest):
    """运行异常检测 Demo"""
    detector = EnsembleDetector(min_votes=2)
    is_anomaly, score, results = detector.detect(request.values, request.current_value)

    return {
        "is_anomaly": is_anomaly,
        "score": score,
        "current_value": request.current_value,
        "algorithm_results": [
            {
                "algorithm": r.algorithm,
                "is_anomaly": r.is_anomaly,
                "score": r.score,
                "expected_value": r.expected_value,
                "detail": r.detail,
            }
            for r in results
        ],
    }


@app.get("/api/v1/anomaly/demo")
def anomaly_detection_demo():
    """异常检测演示：自动生成数据并检测"""
    values, labels = generate_demo_metrics(200, inject_anomaly=True)

    detector = EnsembleDetector(min_votes=2)
    anomalies_found = []

    for i in range(50, len(values)):
        history = values[:i]
        current = values[i]
        is_anomaly, score, _ = detector.detect(history, current)
        if is_anomaly:
            anomalies_found.append(
                {
                    "index": i,
                    "value": round(current, 2),
                    "score": round(score, 3),
                    "actual_anomaly": labels[i] == 1.0,
                }
            )

    return {
        "total_points": len(values),
        "anomalies_detected": len(anomalies_found),
        "anomalies": anomalies_found,
    }


@app.get("/api/v1/agents/status")
async def get_agent_status():
    """查看所有 Agent 状态"""
    return {
        "workflow_nodes": orchestrator.get_workflow_status() if orchestrator else [],
        "event_log_size": len(event_bus.get_event_log()) if hasattr(event_bus, "get_event_log") else 0,
    }


@app.get("/health")
async def health_check():
    return {"status": "healthy", "timestamp": utcnow().isoformat()}
