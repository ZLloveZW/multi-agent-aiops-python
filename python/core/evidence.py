"""Narrow, deterministic checks for contradictions in the current investigation."""

import json
import math
import re
from collections import defaultdict

from core.rca_client import InvestigationError

METRICS = {
    "cpu_usage_percent": ("cpu", 1),
    "memory_usage_percent": ("memory", 1),
    "error_rate": ("error", 100),
}
MEASUREMENT = re.compile(
    r"(cpu|memory|内存|错误率|error[ _]rate)\s*(?:使用率|占用率|usage)?\s*"
    r"(?:=|:|：|为|达到|is)?\s*(\d+(?:\.\d+)?)\s*(?:%|％|percent\b)",
    re.IGNORECASE,
)
VERSION = re.compile(r"(?<![a-z0-9])v\d+(?:\.\d+)*(?![a-z0-9.])", re.IGNORECASE)
DENIAL = re.compile(
    r"\bno (?:version |release |performance )?regression\b|(?:未发现|没有|无)(?:版本|性能)?回退",
    re.IGNORECASE,
)
REGRESSION = re.compile(r"\bregression\b|(?:版本|性能)回退|版本劣化", re.IGNORECASE)


def measurements(line):
    for match in MEASUREMENT.finditer(line):
        prefix = line[: match.start()]
        versions = VERSION.findall(re.split(r"[。;；\n]", prefix)[-1])
        release = versions[-1].lower() if versions else ""
        label = match[1].lower()
        metric = "cpu" if label == "cpu" else "memory" if label in {"memory", "内存"} else "error"
        yield (metric, release), float(match[2])


def observations(calls, service):
    """Yield only successfully observed target data, including omitted counterevidence."""
    target = re.compile(r"(?<![\w.-])" + re.escape(service) + r"(?![\w.-])")
    for call in calls:
        result = call.get("result")
        if (
            not isinstance(result, dict)
            or result.get("status") != "success"
            or result.get("return_code") not in (None, 0)
            or result.get("error")
        ):
            continue
        tool = str(call.get("tool_name")).lower().split("__")[-1]
        data = result.get("data")
        if isinstance(data, str):
            try:
                data = json.loads(data)
            except (ValueError, RecursionError):
                if tool in {"ops_logs", "read_release_comparison"}:
                    for line in data.splitlines():
                        if target.search(line):
                            yield line
                continue
        if tool == "execute_prometheus_instant_query" and isinstance(data, dict):
            payload = data.get("data")
            if data.get("status") == "success" and isinstance(payload, dict):
                data = payload.get("result")
        if not isinstance(data, list):
            continue
        for row in data:
            if not isinstance(row, dict):
                continue
            if tool == "ops_logs" and row.get("service") == service and isinstance(row.get("line"), str):
                yield row["line"]
            if tool not in {"ops_metric", "execute_prometheus_instant_query"}:
                continue
            labels, sample = row.get("metric"), row.get("value")
            if not isinstance(labels, dict) or labels.get("service") != service:
                continue
            spec = METRICS.get(str(labels.get("__name__")))
            if not spec or not isinstance(sample, list) or len(sample) != 2:
                continue
            try:
                value = float(sample[1]) * spec[1]
            except (TypeError, ValueError, OverflowError):
                continue
            if math.isfinite(value):
                yield (spec[0], str(labels.get("release", "")).lower()), value


def check_consistency(report, calls):
    """Compare like-for-like percentages, scoped by service and release. No semantic scoring."""
    facts = defaultdict(list)
    asserts_regression = REGRESSION.search(DENIAL.sub("", report.root_cause))
    for observation in observations(calls, report.target_service):
        if isinstance(observation, str):
            if asserts_regression and DENIAL.search(observation):
                raise InvestigationError("contradictory_evidence")
            for key, value in measurements(observation):
                facts[key].append(value)
        else:
            key, value = observation
            facts[key].append(value)
    for key, claimed in measurements(report.root_cause):
        # Multiple conflicting observations also require human review.
        if any(abs(actual - claimed) > 1.0 for actual in facts[key]):
            raise InvestigationError("contradictory_evidence")
