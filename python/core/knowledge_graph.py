"""服务依赖拓扑。DEPENDS_ON 从调用方指向依赖；影响评估沿反向边遍历。"""
import logging
from collections import Counter, defaultdict, deque
from typing import Any

from core.clock import utcnow

logger = logging.getLogger(__name__)


class ServiceNode:
    """服务节点"""

    def __init__(
        self,
        name: str,
        service_type: str = "microservice",
        namespace: str = "production",
        labels: dict | None = None,
    ):
        self.name = name
        self.service_type = service_type
        self.namespace = namespace
        self.labels = labels or {}


class Relationship:
    """关系边"""

    def __init__(
        self,
        source: str,
        target: str,
        rel_type: str,
        properties: dict | None = None,
    ):
        self.source = source
        self.target = target
        self.rel_type = rel_type
        self.properties = properties or {}


class InMemoryKnowledgeGraph:
    """内存知识图谱 — 不依赖 Neo4j 的本地实现"""

    def __init__(self):
        self._nodes: dict[str, dict[str, Any]] = {}
        self._edges: list[Relationship] = []
        self._adjacency: dict[str, list[tuple[str, str, dict]]] = defaultdict(list)
        self._reverse_adjacency: dict[str, list[tuple[str, str, dict]]] = defaultdict(list)

    def add_node(self, name: str, node_type: str, properties: dict | None = None) -> None:
        self._nodes[name] = {
            "name": name,
            "type": node_type,
            "properties": properties or {},
            "created_at": utcnow().isoformat(),
        }

    def add_relationship(
        self,
        source: str,
        target: str,
        rel_type: str,
        properties: dict | None = None,
    ) -> None:
        rel = Relationship(source, target, rel_type, properties)
        self._edges.append(rel)
        self._adjacency[source].append((target, rel_type, properties or {}))
        self._reverse_adjacency[target].append((source, rel_type, properties or {}))

    def get_node(self, name: str) -> dict[str, Any] | None:
        return self._nodes.get(name)

    def get_dependencies(self, service: str) -> list[str]:
        """获取某服务的所有直接依赖"""
        return [
            target for target, rel_type, _ in self._adjacency.get(service, [])
            if rel_type == "DEPENDS_ON"
        ]

    def get_dependents(self, service: str) -> list[str]:
        """获取依赖某服务的所有上游服务（反向查询）"""
        return [
            source for source, rel_type, _ in self._reverse_adjacency.get(service, [])
            if rel_type == "DEPENDS_ON"
        ]

    def bfs_trace(self, start: str, rel_type: str = "DEPENDS_ON", max_depth: int = 5) -> list[list[str]]:
        """BFS 遍历，返回从 start 出发的所有路径

        面试要点：时间复杂度 O(V+E)，空间复杂度 O(V)
        """
        paths = []
        queue: deque[tuple[str, list[str], int]] = deque()
        queue.append((start, [start], 0))
        visited = {start}

        while queue:
            current, path, depth = queue.popleft()
            if depth >= max_depth:
                continue

            neighbors = [
                target for target, rt, _ in self._adjacency.get(current, [])
                if rt == rel_type
            ]

            if not neighbors:
                paths.append(path)
                continue

            for neighbor in neighbors:
                if neighbor not in visited:
                    visited.add(neighbor)
                    new_path = path + [neighbor]
                    queue.append((neighbor, new_path, depth + 1))
                    paths.append(new_path)

        return paths

    def reverse_bfs_trace(
        self, start: str, rel_type: str = "DEPENDS_ON", max_depth: int = 5
    ) -> list[str]:
        """按反向关系遍历，省略起点，保留旧接口供拓扑查询使用。"""
        seen = {start}
        queue = deque([(start, 0)])
        result = []
        while queue:
            node, depth = queue.popleft()
            if depth >= max_depth:
                continue
            for caller, edge, _ in self._reverse_adjacency.get(node, []):
                if edge == rel_type and caller not in seen:
                    seen.add(caller)
                    result.append(caller)
                    queue.append((caller,depth+1))
        return result

    def find_recent_changes(self, service: str, within_hours: int = 24) -> list[dict]:
        """查询某服务及其依赖的近期变更"""
        changes = []
        affected = [service] + self.get_dependencies(service)
        for svc in affected:
            node = self._nodes.get(svc, {})
            for change in node.get("properties", {}).get("recent_changes", []):
                changes.append({"service": svc, "change": change})
        return changes

    def services(self) -> set[str]:
        return {k for k, node in self._nodes.items()
                if node["type"] not in {"host", "pod", "node", "metric", "change", "alert"}}

    def reachable(self, start: str, *, upstream: bool = False) -> list[str]:
        """默认沿调用方向；评估变更影响时，反向遍历所有直接与间接调用方。"""
        nodes = self.services()
        if start not in nodes:
            return []
        adjacent = self.get_dependents if upstream else self.get_dependencies
        queue = deque([start])
        seen = {start}
        order = []
        while queue:
            node = queue.popleft()
            order.append(node)
            for other in sorted(adjacent(node)):
                if other in nodes and other not in seen:
                    seen.add(other)
                    queue.append(other)
        return order

    def compute_impact_score(self, service: str) -> float:
        affected = self.reachable(service, upstream=True)
        return len(affected) / len(self.services()) if affected else 1.0

    def service_edges(self):
        """Allowlist topology fields. Never expose arbitrary CMDB/Neo4j properties."""
        services = self.services()
        return [
            {
                "source": edge.source, "target": edge.target,
                "origin": edge.properties.get("source", "demo"),
                "state": edge.properties.get("state", "active"),
                "first_seen": edge.properties.get("first_seen"),
                "last_seen": edge.properties.get("last_seen"),
            }
            for edge in self._edges
            if edge.rel_type == "DEPENDS_ON" and edge.source in services and edge.target in services
        ]

    def get_topology_summary(self) -> dict[str, Any]:
        return {
            "total_nodes": len(self._nodes),
            "total_edges": len(self._edges),
            "node_types": dict(Counter(n["type"] for n in self._nodes.values())),
            "services": sorted(self.services()),
            "dependencies": self.service_edges(),
            "nodes": list(self._nodes.keys()),
        }


class Neo4jKnowledgeGraph:
    """Neo4j 知识图谱 — 生产环境使用

    面试要点：
    - 使用 Cypher 查询语言
    - 图数据库适合多跳查询（比关系型数据库高效）
    - 典型查询：MATCH (s:Service)-[:DEPENDS_ON*1..5]->(d) WHERE s.name = $name RETURN d
    """

    def __init__(self, uri: str, user: str, password: str):
        from neo4j import GraphDatabase
        self._driver = GraphDatabase.driver(uri, auth=(user, password))

    def close(self) -> None:
        self._driver.close()

    def snapshot(self) -> InMemoryKnowledgeGraph:
        """一次只读查询，保留孤立服务。"""
        graph = InMemoryKnowledgeGraph()
        with self._driver.session() as session:
            rows = session.run("""
                MATCH (s:Service)
                OPTIONAL MATCH (s)-[:DEPENDS_ON]->(d:Service)
                RETURN s.name AS service, properties(s) AS props, collect(d.name) AS deps
            """)
            for row in rows:
                graph.add_node(row["service"], "service", row["props"])
                for target in row["deps"]:
                    graph.add_relationship(row["service"], target, "DEPENDS_ON", {"source": "neo4j"})
        return graph

    def init_schema(self) -> None:
        """初始化图模式（索引和约束）"""
        with self._driver.session() as session:
            session.run("CREATE CONSTRAINT IF NOT EXISTS FOR (s:Service) REQUIRE s.name IS UNIQUE")
            session.run("CREATE CONSTRAINT IF NOT EXISTS FOR (p:Pod) REQUIRE p.name IS UNIQUE")
            session.run("CREATE CONSTRAINT IF NOT EXISTS FOR (n:Node) REQUIRE n.name IS UNIQUE")
            session.run("CREATE INDEX IF NOT EXISTS FOR (a:Alert) ON (a.timestamp)")

    def add_service(self, name: str, properties: dict | None = None) -> None:
        props = properties or {}
        with self._driver.session() as session:
            session.run(
                "MERGE (s:Service {name: $name}) SET s += $props",
                name=name, props=props,
            )

    def add_dependency(self, source: str, target: str) -> None:
        with self._driver.session() as session:
            session.run(
                """
                MATCH (s:Service {name: $source})
                MATCH (t:Service {name: $target})
                MERGE (s)-[:DEPENDS_ON]->(t)
                """,
                source=source, target=target,
            )

    def find_root_causes(self, service: str, max_depth: int = 5) -> list[dict]:
        """Cypher 查询根因候选"""
        with self._driver.session() as session:
            result = session.run(
                """
                MATCH path = (s:Service {name: $service})-[:DEPENDS_ON*1..$max_depth]->(root)
                WHERE NOT (root)-[:DEPENDS_ON]->()
                RETURN root.name AS root_cause,
                       length(path) AS distance,
                       [n IN nodes(path) | n.name] AS path
                ORDER BY distance ASC
                """,
                service=service, max_depth=max_depth,
            )
            return [dict(record) for record in result]

    def find_recent_changes(self, service: str, hours: int = 24) -> list[dict]:
        """查询关联变更"""
        with self._driver.session() as session:
            result = session.run(
                """
                MATCH (s:Service {name: $service})-[:DEPENDS_ON*0..3]->(dep)
                MATCH (c:Change)-[:AFFECTS]->(dep)
                WHERE c.timestamp > datetime() - duration({hours: $hours})
                RETURN c.description AS change, dep.name AS service, c.timestamp AS time
                ORDER BY c.timestamp DESC
                """,
                service=service, hours=hours,
            )
            return [dict(record) for record in result]


def create_demo_knowledge_graph() -> InMemoryKnowledgeGraph:
    """创建演示用的知识图谱（含预设拓扑数据）"""
    kg = InMemoryKnowledgeGraph()

    services = {
        "api-gateway": {"type": "gateway", "tier": "frontend"},
        "order-service": {"type": "microservice", "tier": "backend", "recent_changes": ["deploy v2.3.1"]},
        "payment-service": {"type": "microservice", "tier": "backend"},
        "inventory-service": {"type": "microservice", "tier": "backend", "recent_changes": ["config: max_conn 100→200"]},
        "user-service": {"type": "microservice", "tier": "backend"},
        "notification-service": {"type": "microservice", "tier": "backend"},
        "mysql-primary": {"type": "database", "tier": "data"},
        "mysql-replica": {"type": "database", "tier": "data"},
        "redis-cache": {"type": "cache", "tier": "data"},
        "elasticsearch": {"type": "search", "tier": "data"},
        "kafka-broker": {"type": "messaging", "tier": "infra"},
    }

    for name, props in services.items():
        kg.add_node(name, node_type=props["type"], properties=props)

    dependencies = [
        ("api-gateway", "order-service", "DEPENDS_ON"),
        ("api-gateway", "user-service", "DEPENDS_ON"),
        ("api-gateway", "inventory-service", "DEPENDS_ON"),
        ("order-service", "payment-service", "DEPENDS_ON"),
        ("order-service", "inventory-service", "DEPENDS_ON"),
        ("order-service", "user-service", "DEPENDS_ON"),
        ("order-service", "kafka-broker", "DEPENDS_ON"),
        ("payment-service", "mysql-primary", "DEPENDS_ON"),
        ("payment-service", "redis-cache", "DEPENDS_ON"),
        ("inventory-service", "mysql-primary", "DEPENDS_ON"),
        ("inventory-service", "elasticsearch", "DEPENDS_ON"),
        ("user-service", "mysql-replica", "DEPENDS_ON"),
        ("user-service", "redis-cache", "DEPENDS_ON"),
        ("notification-service", "kafka-broker", "DEPENDS_ON"),
        ("mysql-replica", "mysql-primary", "DEPENDS_ON"),
    ]

    for source, target, rel_type in dependencies:
        kg.add_relationship(source, target, rel_type)

    node_deployments = [
        ("order-service", "node-1", "RUNS_ON"),
        ("payment-service", "node-2", "RUNS_ON"),
        ("inventory-service", "node-1", "RUNS_ON"),
        ("user-service", "node-3", "RUNS_ON"),
        ("mysql-primary", "node-2", "RUNS_ON"),
        ("redis-cache", "node-3", "RUNS_ON"),
    ]

    for svc, node, rel_type in node_deployments:
        kg.add_node(node, "host")
        kg.add_relationship(svc, node, rel_type)

    return kg
