"""Optional, scoped mirror of the published service graph. Inventory stays read-only."""

from uuid import uuid4

from neo4j import GraphDatabase


def _write(tx, scope, revision, nodes, edges):
    # Serialize refreshes for a scope. Only this publisher owns these labels and edge types.
    tx.run(
        """
        MERGE (g:AIOpsSnapshot {scope: $scope})
        SET g.revision = $revision, g.refreshed_at = datetime()
    """,
        scope=scope,
        revision=revision,
    ).consume()
    tx.run(
        """
        UNWIND $nodes AS name
        MERGE (n:AIOpsService {scope: $scope, name: name})
        SET n.active = true, n.revision = $revision
    """,
        scope=scope,
        revision=revision,
        nodes=nodes,
    ).consume()
    tx.run(
        """
        UNWIND $edges AS e
        MATCH (a:AIOpsService {scope: $scope, name: e.source})
        MATCH (b:AIOpsService {scope: $scope, name: e.target})
        MERGE (a)-[r:AIOPS_DEPENDS_ON {scope: $scope}]->(b)
        SET r.revision = $revision, r.active = true, r.origin = e.origin,
            r.state = e.state, r.first_seen = e.first_seen, r.last_seen = e.last_seen
    """,
        scope=scope,
        revision=revision,
        edges=edges,
    ).consume()
    tx.run(
        """
        MATCH (:AIOpsService {scope: $scope})-[r:AIOPS_DEPENDS_ON {scope: $scope}]->(:AIOpsService {scope: $scope})
        WHERE r.active AND r.revision <> $revision
        SET r.active = false, r.state = 'expired'
    """,
        scope=scope,
        revision=revision,
    ).consume()
    tx.run(
        """
        MATCH (n:AIOpsService {scope: $scope})
        WHERE n.active AND n.revision <> $revision
        SET n.active = false
    """,
        scope=scope,
        revision=revision,
    ).consume()


def publish(config, graph):
    if not config.neo4j_publish or not config.topology_dir:
        return
    nodes = sorted(graph.services())
    if not nodes:
        raise ValueError("Refusing to publish an empty topology")
    with (
        GraphDatabase.driver(
            config.neo4j_uri,
            auth=(config.neo4j_user, config.neo4j_password),
            connection_timeout=4,
            connection_acquisition_timeout=6,
            max_transaction_retry_time=4,
        ) as driver,
        driver.session() as session,
    ):
        session.execute_write(_write, config.neo4j_scope, uuid4().hex, nodes, graph.service_edges())
