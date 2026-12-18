"""Local contract experiment: learn from MCP traces and exercise the resulting SKILL.md files."""

import argparse
import asyncio
import json
import re
import shutil
import tempfile
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from agents.rca_agent import RCAAgent
from config.settings import Settings
from core.event_bus import InMemoryEventBus
from core.holmes import HolmesClient
from core.skill_learning import CHECKS, SKILLS, catalog, digest, materialize
from integration.holmes_smoke import Fixtures, server
from models.events import AlertEvent, IncidentState, Severity

from evaluation.run import HERE, call

SEED = HERE / "skills_v1"
SCENARIOS = HERE / "skill_scenarios.json"
# Synthetic discriminators for the scripted model only. Not production thresholds.
LIMITS = {
    "cpu_throttled_percent": 20,
    "post_gc_heap_percent": 75,
    "db_pool_waiters": 10,
    "failed_probe_count": 5,
    "http_429_percent": 10,
    "worker_busy_percent": 90,
    "backend_latency_ms": 500,
    "blocked_threads": 20,
}


def probes_for(body, metric):
    return re.findall(rf"## Cross-check for high {re.escape(metric)}\s+Query ops_metric for (\w+) ", body)


def locate(messages, metric):
    """Read only catalog metadata from the initial prompt, never a fixture's expected skill."""
    prompt = "\n".join(str(m["content"]) for m in messages if m["role"] in ("user", "system"))
    if (
        "## Cross-check for high " in prompt
        or "A single observation cannot establish causality." in prompt
    ):
        raise ValueError("skill body leaked into initial context")
    found = re.findall(rf"([a-z0-9-]+) \| description: [^\n]*\b{re.escape(metric)}\b", prompt)
    return next(iter(found), "")


class SyntheticModel(Fixtures):
    """Discover a second signal by querying MCP. On replay use the retrieved guide instead."""

    def do_GET(self):
        req = urlsplit(self.path)
        if req.path != "/api/v1/query":
            return self.send_error(404)
        query = parse_qs(req.query)["query"][0]
        service = self.server.service
        rows = []
        for metric, value in self.server.readings.items():
            if query == metric + '{service="' + service + '"}':
                self.server.queries.append(metric)
                rows.append(
                    {
                        "metric": {"service": service, "__name__": metric},
                        "value": [1797000000, str(value)],
                    }
                )
        self.respond({"status": "success", "data": {"resultType": "vector", "result": rows}})

    def open_guide(self, messages, seen, skill):
        if skill and not seen:
            return call("guide", "fetch_skill", {"skill_id": skill})
        return None

    def suggest(self, skill, metric, signal, seen):
        return call(
            "proposal",
            "SuggestSkills",
            {
                "trigger_metric": metric,
                "check_metric": signal,
                "updates_skill": skill,
            },
        )

    def do_POST(self):
        if self.path != "/v1/chat/completions":
            return self.send_error(404)
        req = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        names = {tool["function"]["name"] for tool in req.get("tools", [])}
        messages = req["messages"]
        seen = {m["tool_call_id"]: m["content"] for m in messages if m["role"] == "tool"}
        metric, service = self.server.alert, self.server.service
        skill = locate(messages, metric)
        if request := self.open_guide(messages, seen, skill):
            return self.tools(req, [request])

        guide = seen.get("guide", "")
        learned = probes_for(guide, metric)
        learning = "SuggestSkills" in names or "skill_manage" in names
        if not learning and not learned:
            return self.send_error(400, "No matching check was retrieved on replay")
        if "primary" not in seen:
            # Cold start scans available secondary metrics. No access to the fixture's signal label here.
            probes = learned or sorted(CHECKS)
            return self.tools(
                req,
                [
                    call(key, "ops_metric", {"metric": name, "service": service})
                    for key, name in [("primary", metric), *((p, p) for p in probes if p != metric)]
                ],
            )

        rows = {}
        for key, content in seen.items():
            if key == "primary" or key in LIMITS:
                match = re.search(r'(\[\{"metric":\{[^\n]+\}\])', content)
                if not match:
                    return self.send_error(400)
                rows[key] = json.loads(match.group(1))[0]
        elevated = [k for k, row in rows.items() if k in LIMITS and float(row["value"][1]) > LIMITS[k]]
        confirmed = len(elevated) == 1
        if confirmed and learning and "proposal" not in seen and not learned:
            return self.tools(req, [self.suggest(skill, metric, elevated[0], seen)])
        refs = (
            [
                {"tool_call_id": key, "quote": json.dumps(rows[key], separators=(",", ":"))}
                for key in ["primary", *elevated]
            ]
            if confirmed
            else []
        )
        answer = {
            "status": "confirmed" if confirmed else "inconclusive",
            "target_service": service if confirmed else "",
            "root_cause": f"{metric} with elevated {elevated[0]}"
            if confirmed
            else "Insufficient corroboration",
            "confidence": 0.92 if confirmed else 0.0,
            "evidence": refs,
            # Exercise the adapter only. No healing agent or action is run in this experiment.
            "action": "rate_limit" if confirmed else "none",
        }
        self.completion(req, {"role": "assistant", "content": json.dumps(answer)}, "stop")

    def tools(self, req, calls):
        self.completion(req, {"role": "assistant", "content": None, "tool_calls": calls}, "tool_calls")


async def investigate(agent, model, case, phase):
    """Learn on one service, replay different readings on another, and withhold support on a third."""
    service = {"learn": "order-service", "replay": "payment-service", "negative": "inventory-service"}[
        phase
    ]
    idx = 0 if phase == "learn" else 1
    name, value = case["alert"], case["readings"][idx]
    model.alert, model.service = name, service
    model.readings = {key: 1 for key in LIMITS}
    model.readings[name] = value
    if phase != "negative":
        model.readings[case["signal"]] = case["values"][idx]
    model.queries.clear()
    trace = []
    agent.client.observe = lambda calls, tokens: trace.extend(calls)
    alert = AlertEvent(
        alert_name=name,
        source="metrics",
        severity=Severity.HIGH,
        target_service=service,
        metric_name=name,
        metric_value=value,
        metadata={"direction": "high"},
    )
    state = await agent.process(IncidentState(alert_event=alert, alerts=[alert]))
    event = state.rca_event
    if phase == "negative":
        valid = event.metadata.get("reason") == "inconclusive" and not event.suggested_actions
    else:
        valid = event.metadata["status"] == "confirmed" and event.target_service == service
    if not valid:
        raise RuntimeError(f"{phase} {name}: {event.metadata}")
    fetched = [c["skill"] for c in trace if c["success"] and "skill" in c]
    return event.metadata.get("skill_candidate"), fetched, sorted(model.queries)


def seed_catalog(target):
    """Frozen guide bodies and the same operator-supplied read-only resources in both modes."""
    shutil.copytree(SEED, target)
    for folder in ("references", "templates"):
        shutil.copytree(SKILLS / "cpu-saturation" / folder, target / "cpu-saturation" / folder)


def build_candidates(paths, baseline, target):
    """Materialize into an isolated directory, never into the running skill tree."""
    skills = catalog(baseline)
    if baseline == SEED:
        seed_catalog(target)
    else:
        shutil.copytree(baseline, target)
    changes = {}
    for path in paths:
        check, body = materialize(path, skills)
        if check.name in changes or check.trigger_metric in {c.trigger_metric for c in changes.values()}:
            raise ValueError("conflicting proposals; review separately")
        dest = target / check.name / "SKILL.md"
        dest.parent.mkdir(exist_ok=True)
        dest.write_text(body, encoding="utf-8")
        changes[check.name] = check
    if not changes:
        raise ValueError("empty candidate set")
    return changes


def local_agent(url, key, root, inbox=None, *, auto=False):
    cfg = Settings(
        _env_file=None,
        holmes_url=url,
        holmes_api_key=key,
        holmes_model=None,
        skill_review_dir=inbox,
        auto_skills=auto,
        holmes_timeout=90,
        holmes_min_confidence=0.7,
    )
    return RCAAgent(InMemoryEventBus(), config=cfg, client=HolmesClient(cfg), skill_root=root)


async def experiment(binary, work, proposals=None, scenarios=SCENARIOS):
    cases = json.loads(scenarios.read_text(encoding="utf-8"))
    by_trigger = {c["alert"]: c for c in cases}
    if not cases or len(by_trigger) != len(cases):
        raise ValueError("expected one scenario per trigger")
    baseline = SKILLS if proposals else SEED
    if proposals is None:
        proposals = work / "review"
        with server(binary, None, work, handler=SyntheticModel, skill_root=baseline) as (url, key, model):
            agent = local_agent(url, key, baseline, proposals)
            for case in cases:
                candidate, _, _ = await investigate(agent, model, case, "learn")
                if not candidate:
                    raise RuntimeError(f"No validated candidate: {case['alert']}")
                print(f"Validated {case['alert']} -> {candidate[:10]}", flush=True)
    target = work / "candidate"
    changes = build_candidates(sorted(proposals.glob("*.json")), baseline, target)
    before, after = catalog(baseline), catalog(target)
    results = []
    with server(binary, None, work, handler=SyntheticModel, skill_root=target) as (url, key, model):
        agent = local_agent(url, key, target)
        for name, check in sorted(changes.items()):
            case = by_trigger.get(check.trigger_metric)
            if not case or case["signal"] != check.check_metric:
                raise ValueError(f"No matching replay scenario for {name}")
            expected = probes_for(after[name], check.trigger_metric)
            if check.check_metric not in expected:
                raise ValueError(f"Unusable cross-check in {name}")
            for phase in ("replay", "negative"):
                candidate, fetched, queries = await investigate(agent, model, case, phase)
                if candidate or fetched != [name] or queries != sorted([check.trigger_metric, *expected]):
                    raise RuntimeError(f"Replay mismatch: {phase} {name} {fetched} {queries}")
            results.append(
                {
                    "name": name,
                    "change": "updated" if name in before else "created",
                    "trigger": check.trigger_metric,
                    "check": check.check_metric,
                    "before_sha256": digest(before[name]) if name in before else None,
                    "after_sha256": digest(after[name]),
                    "fetched_on_demand": True,
                    "positive": "confirmed",
                    "negative": "manual_review",
                }
            )
            print(f"Replayed {name}: positive and negative passed", flush=True)
    return {
        "mode": "scripted_synthetic_mcp",
        "baseline": len(before),
        "final": len(after),
        "created": len(after.keys() - before.keys()),
        "updated": sum(after[k] != v for k, v in before.items()),
        "positive_replays": len(results),
        "negative_replays": len(results),
        "skills": results,
    }, target


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--python", type=Path, required=True)
    parser.add_argument("--report", type=Path)
    parser.add_argument("--export-skills", type=Path)
    parser.add_argument("--candidates", type=Path)
    parser.add_argument("--scenarios", type=Path, default=SCENARIOS)
    args = parser.parse_args()
    if args.export_skills and args.export_skills.exists():
        parser.error("Choose a new export directory")
    if args.report and (args.report.exists() or args.report.suffix.lower() != ".json"):
        parser.error("Choose a new .json report")
    with tempfile.TemporaryDirectory() as d:
        result, folder = asyncio.run(experiment(args.python, Path(d), args.candidates, args.scenarios))
        if args.export_skills:
            shutil.copytree(folder, args.export_skills)
        if args.report:
            with args.report.open("x", encoding="utf-8") as out:
                json.dump(result, out, indent=2)
                out.write("\n")
        print(json.dumps({k: v for k, v in result.items() if k != "skills"}))
