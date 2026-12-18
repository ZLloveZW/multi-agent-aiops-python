"""Exercise the live RCA path, candidate gates, frozen experiment and replay isolation."""

import json

import httpx
import pytest
from agents.rca_agent import RCAAgent, verified_evidence
from config.settings import Settings
from core.event_bus import InMemoryEventBus
from core.holmes import Diagnosis, HolmesClient, InvestigationError
from core.skill_learning import (
    CHECKS,
    SKILLS,
    Check,
    catalog,
    digest,
    materialize,
    propose,
    render,
    stage,
)
from evaluation.skill_replay import HERE, SEED, build_candidates, locate, probes_for
from integration.ops_mcp import METRICS
from models.events import AlertEvent, IncidentState, Severity
from pydantic import ValidationError

CPU = Check(
    trigger_metric="cpu_usage_percent",
    check_metric="cpu_throttled_percent",
    updates_skill="cpu-saturation",
)
QUEUE = Check(trigger_metric="queue_depth", check_metric="worker_busy_percent", updates_skill="")
SERVICE = "order-service"


def investigation(check=CPU):
    def tool(key, name, params, data):
        return {
            "tool_call_id": key,
            "tool_name": name,
            "toolset_name": "aiops-observations",
            "result": {"status": "success", "params": params, "data": data},
        }

    calls = []
    if check.updates_skill:
        calls.append(tool("guide", "fetch_skill", {"skill_id": check.name}, "<skill>guide</skill>"))
    refs = []
    for key, metric in [("a", check.trigger_metric), ("b", check.check_metric)]:
        row = {"metric": {"__name__": metric, "service": SERVICE}, "value": [12, "95"]}
        calls.append(tool(key, "ops_metric", {"service": SERVICE, "metric": metric}, json.dumps([row])))
        refs.append({"tool_call_id": key, "quote": json.dumps(row)})
    calls.append(tool("p", "SuggestSkills", check.model_dump(), "Proposal received for validation."))
    return {
        "analysis": json.dumps(
            {
                "status": "confirmed",
                "root_cause": "sensitive-marker",
                "target_service": SERVICE,
                "confidence": 0.92,
                "evidence": refs,
                "action": "scale_up",
            }
        ),
        "tool_calls": calls,
    }


async def run_case(check, data, inbox):
    def mock(request):
        payload = json.loads(request.content)
        if inbox is None:
            assert "frontend_tools" not in payload
        else:
            (tool,) = payload["frontend_tools"]
            assert tool["name"] == "SuggestSkills" and tool["mode"] == "noop"
            assert "SuggestSkills" in payload["additional_system_prompt"]
        return httpx.Response(200, json=data)

    cfg = Settings(_env_file=None, holmes_url="http://fixture.invalid", skill_review_dir=inbox)
    client = HolmesClient(cfg, transport=httpx.MockTransport(mock))
    agent = RCAAgent(InMemoryEventBus(), config=cfg, client=client, skill_root=SEED)
    alert = AlertEvent(
        alert_name="test",
        target_service=SERVICE,
        source="metrics",
        metric_name=check.trigger_metric,
        severity=Severity.HIGH,
        metadata={"direction": "high"},
    )
    return (await agent.process(IncidentState(alert_event=alert))).rca_event


@pytest.mark.asyncio
@pytest.mark.parametrize("check", [CPU, QUEUE])
async def test_opt_in_stages_only_a_data_patch_and_deduplicates(tmp_path, check):
    data = investigation(check)
    assert "skill_candidate" not in (await run_case(check, data, None)).metadata
    before = catalog(SEED)
    event = await run_case(check, data, tmp_path)
    draft = tmp_path / (event.metadata["skill_candidate"] + ".json")
    assert event.metadata["status"] == "confirmed"
    assert draft.exists() and catalog(SEED) == before
    assert "skill_candidate" not in (await run_case(check, data, tmp_path)).metadata
    assert len(list(tmp_path.glob("*.json"))) == 1
    parsed, body = materialize(draft, before)
    assert check == parsed and check.check_metric in body
    assert body.startswith(before.get(check.name, ""))
    for marker in [SERVICE, "sensitive-marker", "Proposal received"]:
        assert marker not in draft.read_text() + body


@pytest.mark.asyncio
async def test_low_confidence_and_failed_queue_are_isolated(tmp_path):
    data = investigation()
    report = json.loads(data["analysis"])
    data["analysis"] = json.dumps({**report, "confidence": 0.4})
    assert (await run_case(CPU, data, tmp_path)).metadata["reason"] == "low_confidence"
    assert not list(tmp_path.iterdir())
    unavailable = tmp_path / "a-file"
    unavailable.touch()
    event = await run_case(CPU, investigation(), unavailable)
    assert event.metadata["skill_review"] == "unavailable"
    assert event.suggested_actions == ["scale_up"]


@pytest.mark.parametrize(
    "fault",
    [
        "service",
        "not_cited",
        "wrong_name",
        "not_fetched",
        "low",
        "nan",
        "late",
        "failed",
        "extra",
        "toolset",
        "traversal",
    ],
)
def test_reject_unsupported_or_untrusted_learnings(fault):
    calls = investigation()["tool_calls"]
    hits = [{"tool_call_id": "a"}, {"tool_call_id": "b"}]
    alerts = [{"name": CPU.trigger_metric, "service": SERVICE, "direction": "high"}]
    second = calls[2]["result"]
    if fault == "service":
        second["data"] = second["data"].replace(SERVICE, "other")
    if fault == "wrong_name":
        second["data"] = second["data"].replace(CPU.check_metric, "other")
    if fault == "not_cited":
        hits.pop()
    if fault == "not_fetched":
        calls.pop(0)
    if fault == "low":
        alerts[0]["direction"] = "low"
    if fault == "nan":
        second["data"] = second["data"].replace("95", "NaN")
    if fault == "late":
        calls[2], calls[3] = calls[3], calls[2]
    if fault == "failed":
        second["status"] = "error"
    if fault == "extra":
        calls[-1]["result"]["params"]["instructions"] = "untrusted content"
    if fault == "toolset":
        calls[2]["toolset_name"] = "another-toolset"
    if fault == "traversal":
        calls[-1]["result"]["params"]["updates_skill"] = "../escape"
    assert propose(calls, hits, alerts, SERVICE) is None


def test_proposal_cannot_be_used_as_evidence():
    data = investigation()
    report = json.loads(data["analysis"])
    report["evidence"].append({"tool_call_id": "p", "quote": "Proposal received"})
    with pytest.raises(InvestigationError, match="unverified_tool_evidence"):
        verified_evidence(Diagnosis(**report), data["tool_calls"])


def test_ambiguous_foreign_and_duplicate_edits_fail(tmp_path):
    seed = catalog(SEED)
    with pytest.raises(ValueError, match="duplicate"):
        render(CPU.model_copy(update={"updates_skill": ""}), seed)
    with pytest.raises(ValueError, match="unmatched"):
        render(CPU.model_copy(update={"updates_skill": "memory-leak"}), seed)
    with pytest.raises(ValidationError):
        Check(trigger_metric="a", check_metric="b", updates_skill="../../skills")
    with pytest.raises(ValueError, match="unsupported"):
        render(CPU.model_copy(update={"check_metric": "untrusted"}), seed)
    with pytest.raises(ValueError, match="already known"):
        render(CPU, {CPU.name: render(CPU, seed)})
    first = stage(CPU, SEED, tmp_path)
    second = stage(CPU.model_copy(update={"check_metric": "blocked_threads"}), SEED, tmp_path)
    paths = [tmp_path / (key + ".json") for key in (first, second)]
    with pytest.raises(ValueError, match="conflicting"):
        build_candidates(paths, SEED, tmp_path / "preview")
    with pytest.raises(ValueError, match="stale"):
        materialize(paths[0], {CPU.name: "modified"})
    paths[0].write_text("{}")
    with pytest.raises(ValueError, match="digest"):
        materialize(paths[0], seed)


def test_progressive_disclosure_and_multiple_revisions():
    description = " * cpu-saturation | description: Investigate high cpu_usage_percent"
    assert locate([{"role": "user", "content": description}], CPU.trigger_metric) == CPU.name
    first = render(CPU, catalog(SEED))
    second = CPU.model_copy(update={"check_metric": "blocked_threads"})
    both = render(second, {CPU.name: first})
    assert probes_for(both, CPU.trigger_metric) == [CPU.check_metric, second.check_metric]
    with pytest.raises(ValueError, match="leaked"):
        locate([{"role": "user", "content": first}], CPU.trigger_metric)


def test_reviewed_release_matches_report():
    assert set(CHECKS) <= METRICS
    before, after = catalog(SEED), catalog(SKILLS)
    report = json.loads((HERE / "skill-replay.json").read_text(encoding="utf-8"))
    assert (report["baseline"], report["final"]) == (len(before), len(after))
    assert report["created"] == len(after.keys() - before.keys())
    assert report["updated"] == sum(after[name] != body for name, body in before.items())
    assert report["positive_replays"] == report["negative_replays"] == len(report["skills"])
    for entry in report["skills"]:
        name = entry["name"]
        assert entry["after_sha256"] == digest(after[name])
        assert entry["before_sha256"] == (digest(before[name]) if name in before else None)
        assert entry["check"] in probes_for(after[name], entry["trigger"])
