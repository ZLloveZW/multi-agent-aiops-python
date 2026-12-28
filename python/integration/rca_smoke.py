"""Only for local integration tests. Exercise the local engine with a scripted model and read-only tools."""

import argparse
import asyncio
import json
import os
import secrets
import sys
import tempfile
import threading
import time
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

TOOL = "execute_prometheus_instant_query"
QUERY = 'cpu_usage_percent{service="order-service"}'
SAMPLES = [
    {"metric": {"service": "order-service", "release": rev}, "value": [1767225600, cpu]}
    for rev, cpu in (("v3", "95"), ("v2", "41"))
]
QUOTES = [json.dumps(s, separators=(",", ":")) for s in SAMPLES]


class Fixtures(BaseHTTPRequestHandler):
    """OpenAI-compatible test double. The second turn requires a real tool result."""

    def log_message(self, format, *args):
        pass

    def do_GET(self):
        req = urlsplit(self.path)
        query = parse_qs(req.query).get("query")
        if req.path == "/api/v1/query" and query == ["up"]:
            return self.respond({"status": "success", "data": {"resultType": "vector", "result": []}})
        if req.path == "/api/v1/query" and query == [QUERY]:
            self.server.mcp_reads.append("ops_metric")
            return self.respond({"status": "success", "data": {"resultType": "vector", "result": SAMPLES}})
        if req.path == "/loki/api/v1/query_range" and query == ['{service="order-service"}']:
            self.server.mcp_reads.append("ops_logs")
            streams = [
                {
                    "stream": {"service": "order-service"},
                    "values": [[str(time.time_ns()), "order-service v3 retry loop at stable request rate"]],
                }
            ]
            return self.respond({"status": "success", "data": {"resultType": "streams", "result": streams}})
        return self.send_error(404)

    def do_POST(self):
        raw = self.rfile.read(int(self.headers["Content-Length"]))
        if self.path == "/api/v1/query":
            if parse_qs(raw.decode()).get("query") != [QUERY]:
                return self.send_error(400)
            self.server.queries.append(QUERY)
            return self.respond(
                {
                    "status": "success",
                    "data": {"resultType": "vector", "result": SAMPLES},
                }
            )
        if self.path != "/v1/chat/completions":
            return self.send_error(404)
        payload = json.loads(raw)
        tools = [t["function"]["name"] for t in payload.get("tools") or []]
        results = [m for m in payload["messages"] if m["role"] == "tool"]

        def invoke(cid, name, args):
            return {"id": cid, "type": "function", "function": {"name": name, "arguments": json.dumps(args)}}

        if not results:
            required = {"fetch_skill", "ops_metric", "ops_logs", "ops_cmdb", TOOL}
            catalog = str(payload["messages"])
            if (
                not required.issubset(tools)
                or "cpu-saturation" not in catalog
                or "Compare CPU with the alert baseline" in catalog
            ):
                print("Unexpected tool or skill catalog", tools, "cpu-saturation" in catalog, flush=True)
                return self.send_error(400)
            calls = [invoke("call_guide", "fetch_skill", {"skill_id": "cpu-saturation"})]
        elif len(results) == 1:
            if "Compare CPU with the alert baseline" not in results[0]["content"]:
                print("Missing skill body", str(results[0])[:350], flush=True)
                return self.send_error(400)
            svc = {"service": "order-service"}
            calls = [
                invoke("call_inventory", "ops_cmdb", svc),
                invoke("call_logs", "ops_logs", svc),
                invoke("call_metric", "ops_metric", {**svc, "metric": "cpu_usage_percent"}),
                invoke("call_release", TOOL, {"query": QUERY, "description": "Compare CPU by release"}),
            ]
        else:
            calls = []
        if calls:
            message = {"role": "assistant", "content": None, "tool_calls": calls}
            finish = "tool_calls"
        else:
            seen = {r["tool_call_id"]: r["content"] for r in results}
            expected = {
                "call_inventory": "previous_release",
                "call_metric": QUOTES[0],
                "call_logs": "order-service v3 retry loop at stable request rate",
                "call_release": QUOTES[1],
            }
            for key, phrase in expected.items():
                if phrase not in seen.get(key, ""):
                    print("Missing tool result", key, str(seen.get(key))[:450], flush=True)
                    return self.send_error(400)
            answer = {
                "status": "confirmed",
                "target_service": "order-service",
                "confidence": 0.93,
                "root_cause": "订单服务 v3 发布后 CPU 升高，v2 对照实例保持正常",
                "evidence": [
                    {"tool_call_id": key, "quote": expected[key]}
                    for key in ("call_logs", "call_metric", "call_release")
                ],
                "action": "rollback",
            }
            message = {
                "role": "assistant",
                "content": json.dumps(answer, ensure_ascii=False),
            }
            finish = "stop"
        self.completion(payload, message, finish)

    def completion(self, payload, message, finish):
        self.server.turns.append(finish)
        data = {
            "id": "chatcmpl-local",
            "object": "chat.completion",
            "created": int(time.time()),
            "model": payload["model"],
            "choices": [{"index": 0, "finish_reason": finish, "message": message}],
            "usage": {
                "prompt_tokens": 100,
                "completion_tokens": 50,
                "total_tokens": 150,
            },
        }
        self.respond(data)

    def respond(self, data):
        body = json.dumps(data).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


@contextmanager
def server(binary, script, work, *, handler=Fixtures, live_model=None, skill_root=None, overlay=None):
    with ThreadingHTTPServer(("127.0.0.1", 0), handler) as model:
        model.turns = []
        model.queries = []
        model.mcp_reads = []
        thread = threading.Thread(target=model.serve_forever, daemon=True)
        thread.start()
        config = {
            "model": "openai/gpt-4o",
            "max_steps": 8,
            "api_base": f"http://127.0.0.1:{model.server_port}/v1",
            "toolsets": {
                "prometheus/metrics": {
                    "enabled": True,
                    "config": {
                        "prometheus_url": f"http://127.0.0.1:{model.server_port}",
                        "tool_calls_return_data": True,
                    },
                }
            },
        }
        if handler is not Fixtures:
            # Evaluation cases use only the three MCP tools against synthetic observations.
            config["toolsets"] = {}
        if live_model:
            config["model"] = live_model
            del config["api_base"]
        (work / "config.yaml").write_text(json.dumps(config), encoding="utf-8")
        env = {
            k: v
            for k, v in os.environ.items()
            if k in ("PATH", "SYSTEMROOT", "SystemRoot", "TEMP", "TMP", "LANG")
        }
        cmdb = work / "cmdb.json"
        cmdb.write_text(
            json.dumps(
                {
                    "order-service": {
                        "release": "v3",
                        "previous_release": "v2",
                        "dependencies": ["payment-service"],
                    }
                }
            )
        )
        env.update(
            OPS_PROMETHEUS_URL=f"http://127.0.0.1:{model.server_port}",
            OPS_LOKI_URL=f"http://127.0.0.1:{model.server_port}",
            OPS_CMDB_FILE=str(cmdb),
            HOME=str(work),
            USERPROFILE=str(work),
            HOLMES_CONFIGPATH_DIR=str(work),
            OPENAI_API_KEY=os.environ["OPENAI_API_KEY"] if live_model else "local-test",
            LITELLM_LOCAL_MODEL_COST_MAP="True",
            DO_NOT_TRACK="1",
            LOG_LEVEL="WARNING",
        )
        if overlay is not None:
            env["OPS_LEARNED_SKILLS"] = str(overlay.resolve())
            env["OPS_SKILL_TEMPORARY_DEMO"] = "1"
        if skill_root is not None:
            env["OPS_SKILLS_DIR"] = str(skill_root.resolve())
        from integration.rca_runtime import compatibility_server, local_engine

        try:
            if script is None:
                with local_engine(binary, work, env) as (address, token, _):
                    yield {
                        "rca_channel": address,
                        "rca_channel_key": token,
                        "holmes_url": None,
                        "holmes_api_key": None,
                    }, model
            else:
                with compatibility_server(binary, work, env, script=script) as (url, token, _):
                    yield {
                        "rca_channel": None,
                        "rca_channel_key": None,
                        "holmes_url": url,
                        "holmes_api_key": token,
                    }, model
        finally:
            model.shutdown()
            thread.join()


def api_restart(cfg):
    """Submit samples through FastAPI and recover the same plan on a second app lifespan."""
    from unittest.mock import patch

    import api.main as api
    from fastapi.testclient import TestClient
    from pydantic import SecretStr

    approval = secrets.token_hex(20)
    cfg.approval_token = SecretStr(approval)
    cfg.aggregation_seconds = 1
    cfg.use_neo4j = False
    prefix = "/api/v1/incidents"
    with patch.object(api, "settings", cfg):
        with TestClient(api.app) as client:
            info = client.get("/").json()
            assert info["holmes_configured"]
            assert info["rca_transport"] == ("local" if cfg.rca_channel else "http")
            for value in [41] * 20 + [95]:
                body = {
                    "target_service": "order-service",
                    "metric_name": "cpu_usage_percent",
                    "metric_value": value,
                    "trace_id": "checkout-api",
                }
                event = client.post(prefix + "/trigger", json=body).raise_for_status().json()
            assert event["status"] == "collecting", event["status"]
            path = prefix + "/" + event["incident_id"]
            until = time.monotonic() + 45
            while time.monotonic() < until:
                event = client.get(path).raise_for_status().json()
                if event["status"] not in ("collecting", "investigating"):
                    break
                time.sleep(0.1)
            assert event["status"] == "pending_approval", event["status"]
            assert event["rca"]["evidence"][-1]["tool"] == TOOL
            digest = event["heal"]["plan_digest"]
        with TestClient(api.app) as client:
            decision = {
                "approved": True,
                "digest": digest,
                "reason": "integration smoke",
            }
            headers = {"Authorization": "Bearer " + approval}
            result = client.post(path + "/approval", headers=headers, json=decision).raise_for_status().json()
            assert result["status"] == "resolved" and result["heal"]["result"] == "verified"
            assert client.get(path).raise_for_status().json()["status"] == "resolved"
            assert client.post(path + "/approval", headers=headers, json=decision).status_code == 409
            print("FastAPI timer, restart, approval and duplicate rejection passed")


def main():
    parser = argparse.ArgumentParser()
    env = Path(__file__).resolve().parents[1] / ".venv-rca"
    executable = env / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    parser.add_argument("--python", type=Path, default=executable)
    parser.add_argument("--server", type=Path, help="Override the vendored server for a compatibility test")
    args = parser.parse_args()
    if not __debug__:
        parser.error("Run without -O so that integration assertions are enabled")
    if not args.python.is_file() or (args.server is not None and not args.server.is_file()):
        parser.error("Run python run_three_agents.py --setup from the repository root")
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    with tempfile.TemporaryDirectory() as directory:
        work = Path(directory)
        with server(args.python.absolute(), args.server.resolve() if args.server else None, work) as (
            connection,
            model,
        ):
            from config.settings import Settings
            from demo import run

            for choice, expected in [
                ("approve", "resolved"),
                ("reject", "rejected"),
                ("rollback", "rolled_back"),
            ]:
                db = work / (choice + ".sqlite")
                cfg = Settings(
                    state_db=str(db),
                    holmes_model=None,
                    **connection,
                    holmes_min_confidence=0.7,
                    aggregation_seconds=60,
                    blast_radius_max_percent=0.2,
                )
                result = asyncio.run(run(db, choice, live=True, config=cfg))
                assert result.status == expected, result.status
                assert result.rca_event.metadata["status"] == "confirmed"
                assert {e.get("tool") for e in result.rca_event.evidence if e.get("tool")} == {
                    "ops_logs",
                    "ops_metric",
                    TOOL,
                }
            api_restart(cfg.model_copy(update={"state_db": str(work / "api.sqlite")}))
            assert model.turns == ["tool_calls", "tool_calls", "stop"] * 4, model.turns
            assert sorted(model.mcp_reads) == sorted(["ops_metric", "ops_logs"] * 4)
            print("Skills and MCP verified: fetch_skill, ops_metric, ops_logs, ops_cmdb")
            assert model.queries == [QUERY] * 4, model.queries
            print(
                "RCA integration passed",
                len(model.queries),
                "PromQL queries",
                model.turns,
            )


if __name__ == "__main__":
    main()
