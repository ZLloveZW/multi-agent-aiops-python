"""Evidence-bound, reviewable Skill proposals. Model output never supplies Markdown or paths."""

import hashlib
import json
import math
import re
from pathlib import Path

from integration.ops_mcp import METRICS
from pydantic import BaseModel, ConfigDict, Field, ValidationError

SKILLS = Path(__file__).resolve().parents[1] / "skills"

# A vocabulary of possible observations, not an incident-to-skill lookup.
# The agent selects a useful second measurement from the actual investigation.
CHECKS = {
    "cpu_throttled_percent": "Compare throttled periods with CPU limits and throughput. High throttling can mask unmet demand even before the host is saturated.",
    "post_gc_heap_percent": "Compare post-GC minima across several collections at similar load. A falling floor suggests transient allocation pressure, not sustained retention.",
    "db_pool_waiters": "Check whether waiters persist alongside acquisition timeouts. A full pool without waiting clients may still be healthy.",
    "failed_probe_count": "Align failed liveness probes with restarts and container exit times. Readiness failures alone do not restart a container.",
    "http_429_percent": "Separate quota rejections from server errors. Check rate-limit logs at matched traffic before attributing a spike to a release.",
    "worker_busy_percent": "Compare busy workers with arrival and drain rates. Backlog with idle workers warrants checking dispatch and consumer connectivity.",
    "backend_latency_ms": "Compare origin latency and request volume with cache behavior. Check backend errors before assuming the cache is the bottleneck.",
    "blocked_threads": "Look for persistent blocked threads and lock contention. Check dependency timeouts before inferring insufficient worker capacity.",
}


class Check(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)
    trigger_metric: str = Field(pattern=r"^[a-z][a-z0-9_]{0,63}$")
    check_metric: str = Field(pattern=r"^[a-z][a-z0-9_]{0,63}$")
    updates_skill: str = Field(pattern=r"^(?:[a-z0-9]+(?:-[a-z0-9]+)*)?$", max_length=80)

    @property
    def name(self):
        return self.updates_skill or self.trigger_metric.replace("_", "-")


def suggestion_tool():
    parameters = Check.model_json_schema()
    parameters["properties"]["trigger_metric"]["enum"] = sorted(METRICS)
    parameters["properties"]["check_metric"]["enum"] = sorted(CHECKS)
    return {
        "name": "SuggestSkills",
        "mode": "noop",
        "description": "Propose one reusable high-alert cross-check for later review. No execution or writes.",
        "parameters": parameters,
        "noop_response": "Proposal received for validation. This is not evidence. Finish the diagnosis.",
    }


REFLECTION = """
After gathering evidence, before the final answer, reflect on any NEW, reusable cross-check
you discovered for a high metric alert. If confirmed by two ops_metric readings for the
same affected service, call SuggestSkills once with trigger_metric (alert), check_metric
(the extra measurement) and updates_skill (exact fetched skill ID, or "" if no skill
matched). Cite both measurements with their tool IDs in the diagnosis. Do not suggest
existing steps, unverified hypotheses, or incident-specific facts. Do not call it if
evidence is inconclusive. Suggestions cannot authorize actions and are never evidence."""


def digest(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def catalog(root):
    return {p.parent.name: p.read_text(encoding="utf-8") for p in sorted(root.glob("*/SKILL.md"))}


def render(check, skills):
    """Derive the operation from the local catalog. Refuse collisions and already known steps."""
    trigger, metric = check.trigger_metric, check.check_metric
    if trigger not in METRICS or metric not in CHECKS or trigger == metric:
        raise ValueError("unsupported measurement")
    matching = [
        name
        for name, body in skills.items()
        if re.search(rf"^description: .*\b{trigger}\b", body.split("\n---\n", 1)[0], re.MULTILINE)
    ]
    if check.updates_skill:
        if matching != [check.name]:
            raise ValueError("ambiguous or unmatched update")
        before = skills[check.name]
        if re.search(rf"\b{metric}\b", before):
            raise ValueError("already known")
    else:
        if matching or check.name in skills:
            raise ValueError("duplicate skill")
        before = (
            f"---\nname: {check.name}\ncategory: application\ndescription: Investigate high {trigger} alerts.\n---\n\n"
            f"Read {trigger} with ops_metric for the affected service. Compare with its baseline "
            "and peers in the same time window. Use ops_logs to look for corroboration.\n"
            "Use read-only tools. Cite measured observations, never this guide. If data is missing "
            "or contradictory, report inconclusive with action none. Do not execute changes.\n"
        )
    return (
        before.rstrip() + f"\n\n## Cross-check for high {trigger}\n\n"
        f"Query ops_metric for {metric} on the same service. {CHECKS[metric]} "
        "If unavailable, report the gap. A single observation cannot establish causality.\n"
    )


def _measured(data, service, metric):
    """Check actual returned labels and a finite sample, never just query arguments."""
    if isinstance(data, str):
        try:
            data = json.loads(data)
        except (ValueError, RecursionError):
            return False
    if not isinstance(data, list):
        return False
    for row in data:
        if not isinstance(row, dict):
            continue
        labels, sample = row.get("metric"), row.get("value")
        if (
            isinstance(labels, dict)
            and labels.get("service") == service
            and labels.get("__name__") == metric
            and isinstance(sample, list)
            and len(sample) == 2
            and type(sample[1]) in (str, int, float)
        ):
            try:
                if math.isfinite(float(sample[1])):
                    return True
            except (ValueError, OverflowError):
                pass
    return False


def propose(calls, hits, alerts, service):
    """Only verified MCP readings before the proposal may support it."""
    observed, fetched = set(), set()
    cited = {hit["tool_call_id"] for hit in hits}
    for call in calls:
        result = call.get("result")
        if (
            not isinstance(result, dict)
            or result.get("status") != "success"
            or result.get("error")
            or result.get("return_code") not in (None, 0)
        ):
            continue
        params = result.get("params")
        if not isinstance(params, dict):
            continue
        name = call.get("tool_name")
        if (
            name == "fetch_skill"
            and isinstance(result.get("data"), str)
            and "<skill>" in result["data"]
            and isinstance(params.get("skill_id"), str)
        ):
            fetched.add(params["skill_id"])
        if (
            name == "ops_metric"
            and call.get("toolset_name") == "aiops-observations"
            and call["tool_call_id"] in cited
            and params.get("service") == service
            and isinstance(params.get("metric"), str)
            and _measured(result.get("data"), service, params["metric"])
        ):
            observed.add(params["metric"])
        if name != "SuggestSkills":
            continue
        try:
            check = Check.model_validate(params)
        except ValidationError:
            return None
        if check.updates_skill and check.name not in fetched:
            return None
        if not {check.trigger_metric, check.check_metric} <= observed:
            return None
        if any(
            a["service"] == service and a["name"] == check.trigger_metric and a["direction"] == "high"
            for a in alerts
        ):
            return check
        return None
    return None


def stage(check, root, inbox):
    """Store a deduplicated data-only candidate outside the live catalog."""
    skills = catalog(root)
    try:
        body = render(check, skills)
    except ValueError:
        return None
    proposal = {
        "check": check.model_dump(),
        "base_sha256": digest(skills.get(check.name, "")),
        "candidate_sha256": digest(body),
    }
    data = json.dumps(proposal, indent=2, sort_keys=True) + "\n"
    key = digest(data)
    inbox.mkdir(mode=0o700, parents=True, exist_ok=True)
    path = inbox / f"{key}.json"
    try:
        with path.open("x", encoding="utf-8") as file:
            file.write(data)
    except FileExistsError:
        return None
    return key


def materialize(path, skills):
    """Rebuild the exact reviewed text and reject tampering or an obsolete base."""
    data = path.read_text(encoding="utf-8")
    if digest(data) != path.stem:
        raise ValueError("invalid candidate digest")
    proposal = json.loads(data)
    check = Check.model_validate(proposal["check"])
    if digest(skills.get(check.name, "")) != proposal["base_sha256"]:
        raise ValueError("stale base")
    body = render(check, skills)
    if digest(body) != proposal["candidate_sha256"]:
        raise ValueError("candidate text changed")
    return check, body
