"""Exercise the same RCA adapter and skills against local data, without running any remediation."""

import argparse
import asyncio
import json
import os
import re
import statistics
import subprocess
import tempfile
import time
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from agents.rca_agent import RCAAgent
from config.settings import Settings
from core.event_bus import InMemoryEventBus
from core.holmes import HolmesClient
from integration.holmes_smoke import Fixtures, server
from models.events import AlertEvent, IncidentState, Severity

HERE = Path(__file__).resolve().parent
SERVICE = "order-service"


def call(key, name, args):
    return {"id": key, "type": "function", "function": {"name": name, "arguments": json.dumps(args)}}


class EvaluationServer(Fixtures):
    """Test double for the responders. Expected answers are never sent to the diagnostic model."""

    def do_GET(self):
        case = self.server.scenario
        request = urlsplit(self.path)
        query = parse_qs(request.query).get("query", [""])[0]
        selector = '{service="' + SERVICE + '"}'
        now = time.time()
        if request.path == "/api/v1/query":
            rows = []
            if query == case["metric"] + selector:
                rows = [
                    {
                        "metric": {"service": SERVICE, "__name__": case["metric"]},
                        "value": [int(now), str(case["value"])],
                    }
                ]
            return self.respond({"status": "success", "data": {"resultType": "vector", "result": rows}})
        if request.path == "/loki/api/v1/query_range":
            streams = []
            if query == selector:
                streams = [{"stream": {"service": SERVICE}, "values": [[str(time.time_ns()), case["log"]]]}]
            return self.respond({"status": "success", "data": {"resultType": "streams", "result": streams}})
        self.send_error(404)

    def do_POST(self):
        if self.path != "/v1/chat/completions" or self.server.live:
            return self.send_error(404)
        payload = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        names = {x["function"]["name"] for x in payload.get("tools", [])}
        if "select_choice" in names:
            # Exercise both branches of upstream scoring; these probes are never quality scores.
            choice = "B" if "NEGATIVE_PROBE" in str(payload["messages"]) else "A"
            self.server.probes.append(choice)
            calls = [call("judge", "select_choice", {"choice": choice, "reasons": ["transport probe"]})]
        else:
            case = self.server.scenario
            seen = {m["tool_call_id"]: m["content"] for m in payload["messages"] if m["role"] == "tool"}
            if not seen and self.server.include_skills:
                if case["skill"] not in str(payload["messages"]):
                    return self.send_error(400)
                calls = [call("guide", "fetch_skill", {"skill_id": case["skill"]})]
            elif not seen or (len(seen) == 1 and "<skill>" in seen.get("guide", "")):
                calls = [
                    call("logs", "ops_logs", {"service": SERVICE}),
                    call("metric", "ops_metric", {"service": SERVICE, "metric": case["metric"]}),
                    call("cmdb", "ops_cmdb", {"service": SERVICE}),
                ]
            else:
                if (
                    case["log"] not in seen.get("logs", "")
                    or case["metric"] not in seen.get("metric", "")
                    or "previous_release" not in seen.get("cmdb", "")
                ):
                    return self.send_error(400)
                confirmed = case["action"] != "none"
                answer = {
                    "status": "confirmed" if confirmed else "inconclusive",
                    "target_service": SERVICE if confirmed else "",
                    "root_cause": case["log"],
                    "confidence": 0.93 if confirmed else 0.0,
                    "action": case["action"],
                    "evidence": [{"tool_call_id": "logs", "quote": case["log"]}] if confirmed else [],
                }
                return self.completion(payload, {"role": "assistant", "content": json.dumps(answer)}, "stop")
        if not all(item["function"]["name"] in names for item in calls):
            return self.send_error(400)
        self.completion(payload, {"role": "assistant", "content": None, "tool_calls": calls}, "tool_calls")


class EvaluationClient(HolmesClient):
    """Judge model text independently of the adapter's generic manual-review fallback."""

    answer: str | None = None

    async def investigate(self, context):
        report, calls = await super().investigate(context)
        self.answer = report.root_cause
        return report, calls


async def diagnose(cfg, case):
    trace = {}

    def observe(calls, tokens):
        successful = [c for c in calls if c["success"]]
        trace["tools"] = [c["name"] for c in successful]
        trace["calls"] = len(calls)
        trace["tokens"] = tokens if type(tokens) is int and tokens > 0 else None
        trace["skills"] = [c["skill"] for c in successful if "skill" in c]

    client = EvaluationClient(cfg, observe=observe)
    agent = RCAAgent(InMemoryEventBus(), config=cfg, client=client)
    alert = AlertEvent(
        alert_name=case["metric"],
        source="metrics",
        severity=Severity.HIGH,
        target_service=SERVICE,
        metric_name=case["metric"],
        metric_value=case["value"],
        metadata={"direction": "high", "expected": case["baseline"]},
    )
    tick = time.perf_counter()
    state = await agent.process(IncidentState(alert_event=alert, alerts=[alert]))
    event = state.rca_event
    manual = case["action"] == "none"
    valid = (
        (event.metadata.get("reason") == "inconclusive" and not event.suggested_actions)
        if manual
        else (
            event.metadata["status"] == "confirmed"
            and event.target_service == SERVICE
            and event.suggested_actions == [case["action"]]
        )
    )
    trace.update(
        id=case["id"],
        elapsed_s=round(time.perf_counter() - tick, 3),
        status=event.metadata["status"],
        reason=event.metadata.get("reason"),
        action=next(iter(event.suggested_actions), "none"),
        target=event.target_service,
        route_ok=valid,
        skill_hit=case["skill"] in trace.get("skills", []),
    )
    return trace, client.answer


def judge(args, work, model, answers):
    env = {
        k: v
        for k, v in os.environ.items()
        if k in ("PATH", "SYSTEMROOT", "SystemRoot", "TEMP", "TMP", "LANG")
    }
    env.update(
        HOME=str(work),
        USERPROFILE=str(work),
        LITELLM_LOCAL_MODEL_COST_MAP="True",
        DO_NOT_TRACK="1",
        CLASSIFIER_MODEL=os.getenv("CLASSIFIER_MODEL", "gpt-4.1") if args.live else "gpt-4o",
    )
    if args.live:
        env["OPENAI_API_KEY"] = os.environ["OPENAI_API_KEY"]
    else:
        base = f"http://127.0.0.1:{model.server_port}/v1"
        env.update(OPENAI_API_KEY="local-test", OPENAI_API_BASE=base, OPENAI_BASE_URL=base)
        answers = [
            {"expected_output": ["POSITIVE_PROBE"], "output": probe}
            for probe in ("POSITIVE_PROBE", "NEGATIVE_PROBE")
        ]
    result = subprocess.run(
        [str(args.python), "-I", str(HERE / "native_judge.py")],
        input=json.dumps(answers),
        cwd=work,
        env=env,
        text=True,
        capture_output=True,
        check=False,
        encoding="utf-8",
        timeout=360,
    )
    if result.returncode:
        if not args.live:
            print(result.stderr[-1300:])
        raise RuntimeError(
            "Native classification failed. Check judge settings and --setup --eval dependencies."
        )
    scores = json.loads(result.stdout.splitlines()[-1])
    if len(scores) != len(answers):
        raise RuntimeError("Incomplete judge response")
    if not args.live and (scores != [1, 0] or model.probes != ["A", "B"]):
        raise RuntimeError("Native classifier wiring failed")
    return scores if args.live else None


async def evaluate_group(args, include_skills):
    cases = json.loads((HERE / "cases.json").read_text(encoding="utf-8"))
    model_name = os.getenv("AIOPS_EVAL_MODEL", "gpt-4o") if args.live else None
    if args.live and any(
        not re.fullmatch(r"[a-zA-Z0-9._-]+", x)
        for x in (model_name, os.getenv("CLASSIFIER_MODEL", "gpt-4.1"))
    ):
        raise ValueError("Use OpenAI model ids without a provider prefix")
    rows = []
    answers = []
    with tempfile.TemporaryDirectory() as d:
        work = Path(d)
        empty = work / "empty"
        empty.mkdir()
        with server(
            args.python,
            None,
            work,
            handler=EvaluationServer,
            skill_root=None if include_skills else empty,
            live_model=("openai/" + model_name if model_name else None),
        ) as (url, key, model):
            model.live = args.live
            model.include_skills = include_skills
            model.probes = []
            cfg = Settings(
                _env_file=None,
                holmes_url=url,
                holmes_api_key=key,
                holmes_model=None,
                auto_skills=False,
                skill_review_dir=None,
                holmes_min_confidence=0.7,
                holmes_timeout=120,
                rca_max_depth=5,
            )
            for case in cases:
                model.scenario = case
                row, output = await diagnose(cfg, case)
                if output is None and not args.live:
                    raise SystemExit(f"{case['id']}: no valid diagnosis ({row['reason']}). Scoring aborted.")
                rows.append(row)
                row["answered"] = output is not None
                if output is not None:
                    answers.append({"expected_output": case["expected_output"], "output": output})
                print(case["id"], row["status"], row["reason"], row.get("tools"), flush=True)
            scores = judge(args, work, model, answers) if answers else []
    if scores is not None:
        for row, score in zip([r for r in rows if r["answered"]], scores, strict=True):
            row["judge_score"] = score
    tokens = [r["tokens"] for r in rows if r.get("tokens")]
    summary = {
        "mode": "live_models_synthetic_data" if args.live else "scripted_contract_only",
        "model": model_name,
        "judge": os.getenv("CLASSIFIER_MODEL", "gpt-4.1") if args.live else "local A/B probes",
        "cases": len(rows),
        "project_skills": include_skills,
        "answered": len(answers),
        "skill_hits": sum(r["skill_hit"] for r in rows),
        "expected_routes": sum(r["route_ok"] for r in rows),
        "mean_latency_s": round(statistics.mean(r["elapsed_s"] for r in rows), 3),
        "mean_tool_calls": statistics.mean(r.get("calls", 0) for r in rows),
        "mean_model_tokens": statistics.mean(tokens) if args.live and len(tokens) == len(rows) else None,
        "judge_pass_rate": sum(scores) / len(rows) if scores is not None else None,
        "end_to_end_pass_rate": (
            sum(r["route_ok"] and r.get("judge_score") == 1 for r in rows) / len(rows) if args.live else None
        ),
    }
    if not args.live:
        for row in rows:
            row["tokens"] = None
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    if not args.live and not all(
        r["route_ok"]
        and r["skill_hit"] == include_skills
        and {"ops_cmdb", "ops_metric", "ops_logs"} <= set(r.get("tools", []))
        for r in rows
    ):
        raise SystemExit("Local protocol regression failed")
    if not args.live and any(r.get("calls") is None for r in rows):
        raise SystemExit("Incomplete investigations. Check diagnosis backend and timeout.")

    return {"summary": summary, "results": rows}


async def evaluate(args):
    report = await evaluate_group(args, True)
    if args.compare:
        control = await evaluate_group(args, False)
        if [row["id"] for row in report["results"]] != [row["id"] for row in control["results"]]:
            raise RuntimeError("Mismatched scenario IDs")
        report["without_project_skills"] = control
    if args.report:
        with args.report.open("x", encoding="utf-8") as output:
            json.dump(report, output, ensure_ascii=False, indent=2)
            output.write("\n")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--python", type=Path, required=True)
    parser.add_argument("--report", type=Path)
    parser.add_argument("--live", action="store_true")
    parser.add_argument("--compare", action="store_true")
    args = parser.parse_args()
    if args.live and not os.getenv("OPENAI_API_KEY"):
        parser.error("--live requires OPENAI_API_KEY")
    if args.report and args.report.suffix.lower() != ".json":
        parser.error("Use a JSON file for --report")
    if args.report and (args.report.exists() or not args.report.parent.is_dir()):
        parser.error("Choose a new --report path in an existing directory")
    if subprocess.call([str(args.python), "-I", "-c", "import autoevals,braintrust"]):
        parser.error("Install evaluator dependencies with python run_three_agents.py --setup --eval")
    asyncio.run(evaluate(args))
