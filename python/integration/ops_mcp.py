"""Read-only, service-scoped MCP tools for diagnosis. Run in its isolated interpreter."""

import json
import os
import re
from datetime import UTC, datetime
from pathlib import Path

import httpx

MAX_BYTES = 1_048_576
SERVICE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,126}")
METRICS = {
    "cpu_usage_percent",
    "memory_usage_percent",
    "db_pool_usage_percent",
    "pod_restarts",
    "error_rate",
    "p99_latency_ms",
    "request_rate",
    "queue_depth",
    "cache_miss_percent",
    "thread_pool_usage_percent",
    "cpu_throttled_percent",
    "post_gc_heap_percent",
    "db_pool_waiters",
    "failed_probe_count",
    "http_429_percent",
    "worker_busy_percent",
    "backend_latency_ms",
    "blocked_threads",
}
REDACT = re.compile(
    r"(?i)\b(?:bearer\s+|(?:authorization|password|secret|token|api[-_]?key|cookie)[\"']?\s*[:=]).*"
)


def validate(service):
    if not SERVICE.fullmatch(service):
        raise ValueError("Invalid service identifier")


def read_api(kind, path, params):
    url = httpx.URL(os.environ[f"OPS_{kind}_URL"])
    if url.scheme not in ("http", "https") or not url.host or url.userinfo or url.query or url.fragment:
        raise ValueError("Invalid datasource base URL")
    headers = {}
    if token := os.getenv(f"OPS_{kind}_TOKEN"):
        headers["Authorization"] = "Bearer " + token
    with (
        httpx.Client(timeout=8, trust_env=False, follow_redirects=False) as client,
        client.stream("GET", str(url).rstrip("/") + path, params=params, headers=headers) as response,
    ):
        if response.status_code != 200:
            raise ValueError("Datasource query failed")
        buf = bytearray()
        for chunk in response.iter_bytes():
            if len(buf) + len(chunk) > MAX_BYTES:
                raise ValueError("Response too large")
            buf.extend(chunk)
    obj = json.loads(buf)
    if obj.get("status") != "success" or not isinstance(obj.get("data", {}).get("result"), list):
        raise ValueError("Datasource returned no valid observations")
    return obj["data"]["result"]


def observations(items):
    if not items:
        raise ValueError("No matching observations")
    return json.dumps(items, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def ops_metric(service: str, metric: str) -> str:
    """Read current Prometheus measurements by service. Pass a metric name, never PromQL.
    Names: cpu_usage_percent, memory_usage_percent, db_pool_usage_percent, pod_restarts,
    error_rate, p99_latency_ms, request_rate, queue_depth, cache_miss_percent,
    thread_pool_usage_percent, cpu_throttled_percent, post_gc_heap_percent,
    db_pool_waiters, failed_probe_count, http_429_percent, worker_busy_percent,
    backend_latency_ms, blocked_threads.
    """
    validate(service)
    if metric not in METRICS:
        raise ValueError("Metric not allowed")
    result = read_api("PROMETHEUS", "/api/v1/query", {"query": metric + '{service="' + service + '"}'})
    rows = []
    for item in result:
        labels = item.get("metric", {})
        if labels.get("service") != service or labels.get("__name__", metric) != metric:
            continue
        val = item.get("value")
        if isinstance(val, list) and len(val) == 2:
            rows.append(
                {
                    "metric": {
                        k: labels[k]
                        for k in ("service", "release", "pod", "namespace", "__name__")
                        if k in labels
                    },
                    "value": val,
                }
            )
    return observations(rows[:20])


def ops_logs(service: str, minutes: int = 15) -> str:
    """Read recent Loki log lines for one service. Window in minutes, 1 to 60."""
    validate(service)
    if type(minutes) is not int or not 1 <= minutes <= 60:
        raise ValueError("Invalid time window")
    now = int(datetime.now(UTC).timestamp() * 1e9)
    streams = read_api(
        "LOKI",
        "/loki/api/v1/query_range",
        {
            "query": '{service="' + service + '"}',
            "start": str(now - minutes * 60 * 10**9),
            "end": str(now),
            "limit": 20,
            "direction": "backward",
        },
    )
    lines = []
    for stream in streams:
        if stream.get("stream", {}).get("service") != service:
            continue
        for ts, line in stream.get("values", []):
            if isinstance(line, str) and line.strip():
                lines.append(
                    {"service": service, "ts": str(ts), "line": REDACT.sub("[REDACTED]", line)[:320]}
                )
    return observations(lines[:20])


def ops_cmdb(service: str) -> str:
    """Look up one service in the operator's CMDB export, including dependencies and deployment versions."""
    validate(service)
    with Path(os.environ["OPS_CMDB_FILE"]).open("rb") as src:
        raw = src.read(MAX_BYTES + 1)
    if len(raw) > MAX_BYTES:
        raise ValueError("CMDB snapshot too large")
    entry = json.loads(raw).get(service)
    if entry is None:
        raise LookupError("Service missing from CMDB")
    if not isinstance(entry, dict):
        raise TypeError("Invalid CMDB record")
    fields = {
        k: entry[k]
        for k in ("release", "previous_release", "changed_at", "environment", "dependencies")
        if entry.get(k)
    }
    if any(not isinstance(v, str) for k, v in fields.items() if k != "dependencies"):
        raise ValueError("Invalid CMDB field")
    deps = fields.get("dependencies", [])
    if not isinstance(deps, list) or any(not isinstance(d, str) or not SERVICE.fullmatch(d) for d in deps):
        raise ValueError("Invalid dependency list")
    if not fields or len(json.dumps(fields)) > 4096:
        raise ValueError("Invalid CMDB record")
    return observations([{"service": service, **fields}])


def main():
    from mcp.server.fastmcp import FastMCP
    from mcp.types import ToolAnnotations

    app = FastMCP("aiops-observations", log_level="WARNING")
    for key, fn in [("PROMETHEUS_URL", ops_metric), ("LOKI_URL", ops_logs), ("CMDB_FILE", ops_cmdb)]:
        if os.getenv("OPS_" + key):
            app.tool(
                annotations=ToolAnnotations(readOnlyHint=True, destructiveHint=False), structured_output=False
            )(fn)
    app.run(transport="stdio")


if __name__ == "__main__":
    main()
