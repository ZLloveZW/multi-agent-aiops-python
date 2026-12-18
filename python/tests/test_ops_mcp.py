import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import httpx
import pytest

from agents.rca_agent import verified_evidence
from config.settings import Settings
from core.holmes import Diagnosis, HolmesClient, InvestigationError
from integration import ops_mcp as ops
from integration.holmes_runtime import configure_investigation
from integration.replay import example


def test_launcher_loads_skills_and_only_configured_sources(monkeypatch, tmp_path):
    for key in ("OPS_LOKI_URL", "OPS_PROMETHEUS_URL", "OPS_CMDB_FILE"):
        monkeypatch.delenv(key, raising=False)
    cfg = SimpleNamespace(custom_skill_paths=[], mcp_servers={})
    configure_investigation(cfg)
    assert not cfg.mcp_servers
    root = Path(cfg.custom_skill_paths[0])
    cases = json.loads((root.parent / "evaluation/cases.json").read_text(encoding="utf-8"))
    for case in cases:
        body = (root / case["skill"] / "SKILL.md").read_text(encoding="utf-8")
        assert f"name: {case['skill']}\n" in body
    monkeypatch.setenv("OPENAI_API_KEY", "never-forward")
    monkeypatch.setenv("AIOPS_APPROVAL_TOKEN", "never-forward")
    monkeypatch.setenv("OPS_LOKI_TOKEN", "not-configured")
    monkeypatch.setenv("OPS_PROMETHEUS_URL", "https://metrics.invalid")
    monkeypatch.setenv("OPS_PROMETHEUS_TOKEN", "read-only")
    snapshot = tmp_path / "services.json"
    snapshot.write_text("{}")
    monkeypatch.setenv("OPS_CMDB_FILE", str(snapshot))
    configure_investigation(cfg)
    assert len(cfg.custom_skill_paths) == 1
    config = cfg.mcp_servers["aiops-observations"]["config"]
    assert config["mode"] == "stdio"
    assert config["env"] == {
        "OPS_PROMETHEUS_URL": "https://metrics.invalid",
        "OPS_PROMETHEUS_TOKEN": "read-only",
        "OPS_CMDB_FILE": str(snapshot.resolve()),
    }
    with pytest.raises(ValueError, match="Duplicate"):
        configure_investigation(cfg)


def test_bounded_queries_reject_raw_expressions(monkeypatch):
    fetch = Mock()
    monkeypatch.setattr(ops, "read_api", fetch)
    for service in ('x"} or up', "x\n", "../file", ""):
        with pytest.raises(ValueError):
            ops.ops_metric(service, "error_rate")
    with pytest.raises(ValueError):
        ops.ops_metric("api", "sum(request_rate)")
    for window in [True, 0, 61, 0.25]:
        with pytest.raises(ValueError):
            ops.ops_logs("api", window)
    fetch.assert_not_called()


@pytest.mark.parametrize(
    "url", ["ftp://metrics.invalid", "http://a:b@metrics.invalid", "https://metrics.invalid/?k=v"]
)
def test_bad_base_url(monkeypatch, url):
    monkeypatch.setenv("OPS_PROMETHEUS_URL", url)
    with pytest.raises(ValueError, match="datasource base URL"):
        ops.ops_metric("api", "error_rate")


def test_metrics_are_service_scoped(monkeypatch):
    ok = {"metric": {"service": "api", "pod": "api-a", "secret": "do not return"}, "value": [12, "10"]}
    other = {"metric": {"service": "worker"}, "value": [12, "42"]}
    fetch = Mock(return_value=[other, ok])
    monkeypatch.setattr(ops, "read_api", fetch)
    assert json.loads(ops.ops_metric("api", "error_rate")) == [
        {"metric": {"service": "api", "pod": "api-a"}, "value": [12, "10"]}
    ]
    fetch.assert_called_once_with("PROMETHEUS", "/api/v1/query", {"query": 'error_rate{service="api"}'})
    fetch.return_value = [other]
    with pytest.raises(ValueError, match="No matching"):
        ops.ops_metric("api", "error_rate")


def test_log_redaction_and_window(monkeypatch):
    fetch = Mock(
        return_value=[
            {"stream": {"service": "worker"}, "values": [["0", "unrelated"]]},
            {
                "stream": {"service": "api"},
                "values": [["1", "failed token=secret"], ["2", "Bearer private"]] * 12,
            },
        ]
    )
    monkeypatch.setattr(ops, "read_api", fetch)
    logs = json.loads(ops.ops_logs("api", 5))
    assert len(logs) == 20
    assert {row["line"] for row in logs} == {"failed [REDACTED]", "[REDACTED]"}
    kind, path, params = fetch.call_args.args
    assert (kind, path, params["query"]) == ("LOKI", "/loki/api/v1/query_range", '{service="api"}')
    assert int(params["end"]) - int(params["start"]) == 300 * 10**9


def test_cmdb_restricts_returned_fields(monkeypatch, tmp_path):
    path = tmp_path / "cmdb.json"
    monkeypatch.setenv("OPS_CMDB_FILE", str(path))
    path.write_text(json.dumps({"api": {"release": "v3", "token": "hidden"}, "other": {"release": "v4"}}))
    assert json.loads(ops.ops_cmdb("api")) == [{"service": "api", "release": "v3"}]
    with pytest.raises(LookupError):
        ops.ops_cmdb("missing")
    path.write_text(json.dumps({"api": {"dependencies": [{"token": "hidden"}]}}))
    with pytest.raises(ValueError):
        ops.ops_cmdb("api")
    monkeypatch.setattr(ops, "MAX_BYTES", 5)
    with pytest.raises(ValueError, match="too large"):
        ops.ops_cmdb("api")


@pytest.mark.parametrize(
    "tool", ["fetch_skill", "ops_cmdb", "mcp__inventory__ops_cmdb", "mcp__local__fetch_skill"]
)
def test_reference_material_cannot_authorize_remediation(tool):
    result = example()
    result["tool_calls"][0]["tool_name"] = tool
    with pytest.raises(InvestigationError, match="unverified_tool_evidence"):
        verified_evidence(Diagnosis.model_validate_json(result["analysis"]), result["tool_calls"])


@pytest.mark.asyncio
async def test_evaluation_observer_drops_arguments_and_observations():
    payload = example()
    payload["tool_calls"].append(
        {
            "tool_name": "fetch_skill",
            "tool_call_id": "guide",
            "result": {"status": "success", "params": {"skill_id": "cpu-saturation", "token": "private"}},
        }
    )
    payload["metadata"] = {"costs": {"total_tokens": 240}}
    observe = Mock()
    transport = httpx.MockTransport(lambda req: httpx.Response(200, json=payload))
    cfg = Settings(_env_file=None, holmes_url="http://fixture.invalid")
    await HolmesClient(cfg, observe=observe, transport=transport).investigate({})
    observe.assert_called_once_with(
        [
            {"name": "read_release_comparison", "success": True},
            {"name": "fetch_skill", "success": True, "skill": "cpu-saturation"},
        ],
        240,
    )


@pytest.mark.asyncio
async def test_judge_gets_model_text_on_inconclusive_diagnosis(monkeypatch):
    from evaluation.run import diagnose

    result = example()
    answer = json.loads(result["analysis"])
    answer.update(
        status="inconclusive",
        root_cause="需要对照版本的 CPU 数据",
        action="none",
        confidence=0,
        evidence=[],
        target_service="",
    )
    result["analysis"] = json.dumps(answer)
    transport = httpx.MockTransport(lambda _: httpx.Response(200, json=result))
    original = HolmesClient.__init__

    def init(self, cfg, **kwargs):
        original(self, cfg, transport=transport, **kwargs)

    monkeypatch.setattr(HolmesClient, "__init__", init)
    cfg = Settings(_env_file=None, holmes_url="http://fixture.invalid")
    case = {
        "id": "inconclusive",
        "metric": "cpu_usage_percent",
        "baseline": 40,
        "value": 98,
        "skill": "cpu-saturation",
        "action": "none",
    }
    row, text = await diagnose(cfg, case)
    assert row["route_ok"] and row["reason"] == "inconclusive"
    assert text == answer["root_cause"]
    assert text not in json.dumps(row, ensure_ascii=False)
