"""Process-local monitoring. Metric labels never contain incident IDs, logs or credentials."""

from prometheus_client import CollectorRegistry, Counter, Gauge
from prometheus_client.core import CounterMetricFamily, GaugeMetricFamily


class Telemetry:
    def __init__(self, flow):
        self.flow = flow
        self.registry = CollectorRegistry()
        self.registry.register(self)
        self.samples = Counter(
            "aiops_prometheus_samples",
            "Samples inspected by the source poller",
            ["result"],
            registry=self.registry,
        )
        self.errors = Counter(
            "aiops_integration_errors",
            "Integration errors since process start",
            ["integration"],
            registry=self.registry,
        )
        self.success = Gauge(
            "aiops_last_success_timestamp_seconds",
            "Last successful integration operation",
            ["integration"],
            registry=self.registry,
        )
        for name in ("prometheus", "neo4j_publish", "topology_refresh"):
            self.errors.labels(name)
            self.success.labels(name)
        for result in ("accepted", "duplicate", "invalid"):
            self.samples.labels(result)

    def collect(self):
        rows = self.flow.get_workflow_status()
        for name, key, help_text in (
            ("aiops_agent_processed", "processed_count", "Completed agent calls"),
            ("aiops_agent_errors", "error_count", "Agent processing errors"),
        ):
            counter = CounterMetricFamily(name, help_text, labels=["agent"])
            for row in rows:
                counter.add_metric([row["type"]], row[key])
            yield counter
        latency = GaugeMetricFamily(
            "aiops_agent_mean_latency_seconds", "Mean duration of completed calls", labels=["agent"]
        )
        for row in rows:
            latency.add_metric([row["type"]], row["avg_latency_ms"] / 1000)
        yield latency
        yield GaugeMetricFamily(
            "aiops_collecting", "Open alert windows", value=len(self.flow.monitor.pending)
        )
        yield GaugeMetricFamily(
            "aiops_investigating", "In-flight cases", value=len(self.flow.investigating)
        )
        yield GaugeMetricFamily(
            "aiops_baselines", "Series in memory", value=len(self.flow.monitor.history)
        )
