"""Poll raw Prometheus samples, preserving source timestamps across overlapping polls."""

import asyncio
import json
import logging
import math
import time
from collections import OrderedDict
from datetime import UTC, datetime

import httpx
from agents.monitor_agent import series_key
from core.topology import NAME

logger = logging.getLogger(__name__)
MAX_BYTES = 1024 * 1024
MAX_SERIES = 200
MAX_SAMPLES = 2000
LABELS = frozenset(
    (
        "tenant",
        "cluster",
        "namespace",
        "environment",
        "env",
        "region",
        "pod",
        "container",
        "instance",
        "job",
        "release",
        "version",
        "device",
        "method",
        "status",
        "route",
    )
)


class PrometheusSource:
    def __init__(self, config, flow, telemetry):
        self.cfg = config
        self.flow = flow
        self.telemetry = telemetry
        self.seen = OrderedDict()

    async def fetch(self, client, metric):
        # Raw range selectors return scrape times. Instant vectors can repeat an old value at a new time.
        params = {"query": f'{metric}{{service!=""}}[{self.cfg.monitor_check_interval * 2}s]'}
        url = str(self.cfg.prometheus_url).rstrip("/") + "/api/v1/query"
        headers = {}
        if self.cfg.prometheus_token:
            headers["Authorization"] = "Bearer " + self.cfg.prometheus_token.get_secret_value()
        body = bytearray()
        async with client.stream("GET", url, params=params, headers=headers) as response:
            response.raise_for_status()
            async for chunk in response.aiter_bytes(65536):
                if len(body) + len(chunk) > MAX_BYTES:
                    raise ValueError("Prometheus response too large")
                body.extend(chunk)
        result = json.loads(body)
        data = result["data"]
        if result["status"] != "success" or data["resultType"] != "matrix":
            raise ValueError("Expected a sample matrix")
        return data["result"]

    def parse(self, metric, rows, now):
        if not isinstance(rows, list) or len(rows) > MAX_SERIES:
            raise ValueError("Unexpected series count")
        points = []
        keys = set()
        for row in rows:
            labels = row["metric"]
            service = labels.get("service")
            if (
                not isinstance(service, str)
                or not NAME.fullmatch(service)
                or labels.get("__name__", metric) != metric
            ):
                self.telemetry.samples.labels("invalid").inc()
                continue
            stable = {k: v for k, v in labels.items() if k in LABELS}
            if any(not isinstance(v, str) or len(v) > 256 for v in stable.values()):
                raise ValueError("Invalid labels")
            key = series_key(service, metric, stable)
            if key in keys:
                raise ValueError("Ambiguous series after label projection")
            keys.add(key)
            for sample in row["values"]:
                try:
                    stamp, value = map(float, sample)
                    if not (
                        math.isfinite(value)
                        and now - 2 * self.cfg.monitor_check_interval <= stamp <= now + 5
                    ):
                        raise ValueError("Invalid or stale sample")
                except (ValueError, TypeError, OverflowError):
                    self.telemetry.samples.labels("invalid").inc()
                    continue
                points.append((stamp, key, service, stable, value))
                if len(points) > MAX_SAMPLES:
                    raise ValueError("Too many samples")
        return points

    async def poll(self, client):
        points = []
        complete = True
        for metric in self.cfg.prometheus_metrics:
            try:
                async with asyncio.timeout(10):
                    rows = await self.fetch(client, metric)
                points.extend((*p, metric) for p in self.parse(metric, rows, time.time()))
            except (
                httpx.HTTPError,
                TimeoutError,
                ValueError,
                TypeError,
                KeyError,
                AttributeError,
                RecursionError,
            ):
                complete = False
                self.telemetry.errors.labels("prometheus").inc()
                logger.warning("Skipped Prometheus query for %s", metric)
        for stamp, key, service, labels, value, metric in sorted(points, key=lambda p: p[0]):
            if stamp <= self.seen.get(key, 0):
                self.telemetry.samples.labels("duplicate").inc()
                continue
            data = {
                "service": service,
                "metric_name": metric,
                "value": value,
                "labels": labels,
                "source": "prometheus",
                "observed_at": datetime.fromtimestamp(stamp, UTC).isoformat(),
            }
            state = await self.flow.run(metadata={"metric_data": data})
            if state.status == "failed":
                self.telemetry.errors.labels("prometheus").inc()
                complete = False
                continue
            self.seen[key] = stamp
            self.seen.move_to_end(key)
            if len(self.seen) > 10000:
                self.seen.popitem(last=False)
            self.telemetry.samples.labels("accepted").inc()
        if complete:
            self.telemetry.success.labels("prometheus").set_to_current_time()

    async def run(self, done):
        async with httpx.AsyncClient(timeout=8, trust_env=False, follow_redirects=False) as client:
            while not done.is_set():
                try:
                    await self.poll(client)
                except Exception as exc:  # noqa: BLE001 - keep the poller alive and avoid logging input data
                    self.telemetry.errors.labels("prometheus").inc()
                    logger.error("Prometheus polling failed (%s)", type(exc).__name__)
                try:
                    await asyncio.wait_for(done.wait(), self.cfg.monitor_check_interval)
                except TimeoutError:
                    continue
