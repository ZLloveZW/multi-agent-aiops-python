"""Run inside the CI app container. Verify service discovery, scraping, sampling and graph sync."""

import os
import time
from urllib.request import urlopen

import httpx
from neo4j import GraphDatabase
from neo4j.exceptions import DriverError, Neo4jError
from prometheus_client.parser import text_string_to_metric_families


def ready(driver):
    with urlopen("http://127.0.0.1:8000/metrics", timeout=5) as response:
        metrics = list(text_string_to_metric_families(response.read().decode()))
    ingested = any(
        s.name == "aiops_prometheus_samples_total" and s.labels["result"] == "accepted" and s.value > 0
        for family in metrics
        for s in family.samples
    )
    if not ingested:
        return False
    result = httpx.get("http://prometheus:9090/api/v1/query", params={"query": 'up{job="aiops-agents"}'})
    result.raise_for_status()
    if not any(item["value"][1] == "1" for item in result.json()["data"]["result"]):
        return False
    with driver.session() as session:
        record = session.run(
            """
            MATCH (a:AIOpsService {scope: $scope, name: 'order-service'})
                  -[r:AIOPS_DEPENDS_ON {active: true}]->
                  (b:AIOpsService {scope: $scope, name: 'payment-service'})
            RETURN count(r) AS total
        """,
            scope=os.environ["AIOPS_NEO4J_SCOPE"],
        ).single()
        return record["total"] == 1


if __name__ == "__main__":
    with GraphDatabase.driver(
        os.environ["AIOPS_NEO4J_URI"],
        auth=(os.environ["AIOPS_NEO4J_USER"], os.environ["AIOPS_NEO4J_PASSWORD"]),
        connection_timeout=3,
    ) as driver:
        for _ in range(60):
            try:
                if ready(driver):
                    print("Prometheus scrape, scheduled intake and scoped graph publication passed")
                    break
            except (DriverError, Neo4jError, httpx.HTTPError, OSError):
                pass
            time.sleep(3)
        else:
            raise SystemExit("Timed out waiting for the Compose integration")
