"""Single-environment snapshots assembled from inventory, CMDB and OTLP JSON."""

import json
import math
import re
import sqlite3
import time
from contextlib import closing

from core.knowledge_graph import InMemoryKnowledgeGraph, Neo4jKnowledgeGraph

HOUR = 3600
NAME = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.:-]{0,127}")


def read_json(path):
    with path.open("rb") as source:
        data = source.read(16 * 1024 * 1024 + 1)
    if len(data) > 16 * 1024 * 1024:
        raise ValueError("topology input exceeds 16 MiB")
    return json.loads(data)


def name(value):
    if not isinstance(value, str) or not NAME.fullmatch(value):
        raise ValueError("invalid topology service")
    return value


def attributes(obj):
    return {a["key"]: a["value"].get("stringValue") for a in obj.get("attributes", [])}


def spans(batch, now):
    """Retain identifiers and canonical service names only, never raw spans or queries."""
    for group in batch["resourceSpans"]:
        service = attributes(group["resource"]).get("service.name")
        if not service:
            continue
        for scope in group.get("scopeSpans", []):
            for span in scope.get("spans", []):
                trace, sid = span["traceId"].lower(), span["spanId"].lower()
                if not (
                    re.fullmatch("[0-9a-f]{32}", trace)
                    and int(trace, 16)
                    and re.fullmatch("[0-9a-f]{16}", sid)
                    and int(sid, 16)
                ):
                    continue
                seen = int(span.get("endTimeUnixNano") or span["startTimeUnixNano"]) / 1e9
                if not 0 < seen <= now:
                    continue
                kind = span.get("kind")
                client = kind in (3, "SPAN_KIND_CLIENT", "CLIENT")
                server = kind in (2, "SPAN_KIND_SERVER", "SERVER")
                attrs = attributes(span)
                db = attrs.get("db.system.name") or attrs.get("db.system")
                host = attrs.get("server.address") or attrs.get("net.peer.name")
                target = host if client and db and host and NAME.fullmatch(host) else None
                yield (
                    trace,
                    sid,
                    span.get("parentSpanId", "").lower(),
                    name(service),
                    "client" if client else "server" if server else "other",
                    target,
                    seen,
                )


def inventory(folder, graph):
    cmdb = read_json(folder / "cmdb.json")
    if not isinstance(cmdb, dict) or not cmdb:
        raise ValueError("expected a non-empty CMDB snapshot")
    for service, meta in cmdb.items():
        if not isinstance(meta, dict) or not isinstance(meta.get("dependencies", []), list):
            raise TypeError("invalid CMDB dependency list")
        graph.add_node(name(service), "service", meta)
    known = graph.services()
    for service, meta in cmdb.items():
        for target in meta.get("dependencies", []):
            if name(target) not in known:
                known.add(target)
                graph.add_node(target, "service")
            if target not in graph.get_dependencies(service):
                graph.add_relationship(service, target, "DEPENDS_ON", {"source": "cmdb"})


class TraceIndex:
    def __init__(self, folder, ttl):
        self.folder = folder
        self.ttl = ttl

    def update(self, graph, now):
        traces = self.folder / "traces.json"
        health = self.folder / "collector.json"
        healthy = False
        if health.is_file():
            info = read_json(health)
            stamp = float(info["timestamp"])
            healthy = info.get("healthy") is True and math.isfinite(stamp) and 0 <= now - stamp <= HOUR
        with closing(sqlite3.connect(self.folder / "topology.sqlite")) as db, db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS span(
                    trace TEXT, sid TEXT, parent TEXT, service TEXT, kind TEXT, target TEXT,
                    seen REAL, PRIMARY KEY(trace, sid));
                CREATE TABLE IF NOT EXISTS edge(
                    src TEXT, dst TEXT, first_seen REAL, last_seen REAL, state TEXT,
                    healthy_hours INTEGER DEFAULT 0, checked REAL, PRIMARY KEY(src,dst));
            """)
            if traces.is_file():
                db.executemany(
                    "INSERT OR IGNORE INTO span VALUES(?,?,?,?,?,?,?)", spans(read_json(traces), now)
                )
            # Process both arrival orders. A new snapshot may overlap the preceding one.
            db.execute("""
                INSERT INTO edge(src,dst,first_seen,last_seen,state)
                SELECT src,dst,min(t),max(t),'active' FROM (
                    SELECT c.service src,s.service dst,max(s.seen,c.seen) t
                    FROM span s JOIN span c ON s.trace=c.trace AND s.parent=c.sid
                    WHERE c.kind='client' AND s.kind='server'
                    UNION ALL SELECT service,target,seen FROM span WHERE target IS NOT NULL
                ) WHERE src != dst GROUP BY src,dst
                ON CONFLICT(src,dst) DO UPDATE SET
                    first_seen=min(first_seen,excluded.first_seen),
                    last_seen=excluded.last_seen,state='active',healthy_hours=0,checked=NULL
                WHERE excluded.last_seen > edge.last_seen
            """)
            db.execute("DELETE FROM span WHERE seen < ?", (now - HOUR,))
            live = {r[0] for r in db.execute("SELECT DISTINCT service FROM span")}
            self.scan(db, now, live if healthy else set())
            nodes = graph.services()
            for src, dst, first, last, state in db.execute(
                "SELECT src,dst,first_seen,last_seen,state FROM edge WHERE state!='expired'"
            ):
                for node in (src, dst):
                    if node not in nodes:
                        graph.add_node(node, "service")
                        nodes.add(node)
                if dst not in graph.get_dependencies(src):
                    graph.add_relationship(
                        src,
                        dst,
                        "DEPENDS_ON",
                        {
                            "source": "trace",
                            "first_seen": first,
                            "last_seen": last,
                            "state": state,
                        },
                    )

    def scan(self, db, now, reporting):
        # Missing hours cannot count towards expiry. A long outage breaks the streak.
        rows = db.execute(
            """
            SELECT src,dst,checked,healthy_hours FROM edge WHERE state!='expired'
            AND last_seen <= ? AND (checked IS NULL OR checked <= ?)
        """,
            (now - self.ttl, now - HOUR),
        ).fetchall()
        for src, dst, checked, hours in rows:
            if src not in reporting:
                hours = -1  # No valid starting point for the next interval.
            elif checked is None or now - checked > HOUR * 1.5:
                hours = 0
            else:
                hours += 1
            state = "expired" if hours >= 48 else "suspect"
            db.execute(
                "UPDATE edge SET checked=?,healthy_hours=?,state=? WHERE src=? AND dst=?",
                (now, hours, state, src, dst),
            )


def snapshot(config, now=None):
    """Only publish a fully assembled graph. The separate, optional publisher does not feed back into this read."""
    graph = InMemoryKnowledgeGraph()
    if config.use_neo4j:
        neo = Neo4jKnowledgeGraph(config.neo4j_uri, config.neo4j_user, config.neo4j_password)
        try:
            graph = neo.snapshot()
        finally:
            neo.close()
        if not graph.services():
            raise ValueError("empty Neo4j inventory")
    if config.topology_dir:
        inventory(config.topology_dir, graph)
        TraceIndex(config.topology_dir, config.trace_ttl_hours * HOUR).update(
            graph,
            time.time() if now is None else now,
        )
    return graph
