"""Only for local integration tests. Run the upstream server with a fixed model and a read-only tool."""

import argparse
import asyncio
import json
import os
import secrets
import socket
import subprocess
import sys
import tempfile
import threading
import time
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs

import httpx

TOOL = "execute_prometheus_instant_query"
QUERY = 'cpu_usage_percent{service="order-service"}'
SAMPLES = [
    {"metric": {"service": "order-service", "release": rev}, "value": [1767225600, cpu]}
    for rev, cpu in (("v3", "95"), ("v2", "41"))
]
QUOTES = [json.dumps(s, separators=(",", ":")) for s in SAMPLES]


class Fixtures(BaseHTTPRequestHandler):
    """OpenAI-compatible test double. The second turn requires a real Holmes tool result."""

    def log_message(self, format, *args):
        pass

    def do_GET(self):
        if self.path != "/api/v1/query?query=up":
            return self.send_error(404)
        self.respond({"status": "success", "data": {"resultType": "vector", "result": []}})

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
        if not results:
            if TOOL not in tools:
                print("Missing fixture tool", tools, flush=True)
                return self.send_error(400)
            message = {
                "role": "assistant",
                "content": None,
                "tool_calls": [
                    {
                        "id": "call_release",
                        "type": "function",
                        "function": {
                            "name": TOOL,
                            "arguments": json.dumps(
                                {
                                    "query": QUERY,
                                    "description": "Compare CPU by release",
                                }
                            ),
                        },
                    }
                ],
            }
            finish = "tool_calls"
        else:
            if not all(q in results[-1]["content"] for q in QUOTES):
                print("No release observations", str(results[-1])[:1200], flush=True)
                return self.send_error(400)
            answer = {
                "status": "confirmed",
                "target_service": "order-service",
                "confidence": 0.93,
                "root_cause": "订单服务 v3 发布后 CPU 升高，v2 对照实例保持正常",
                "evidence": [{"tool_call_id": results[-1]["tool_call_id"], "quote": q} for q in QUOTES],
                "action": "rollback",
            }
            message = {
                "role": "assistant",
                "content": json.dumps(answer, ensure_ascii=False),
            }
            finish = "stop"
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
def server(binary, script, work):
    with ThreadingHTTPServer(("127.0.0.1", 0), Fixtures) as model:
        model.turns = []
        model.queries = []
        thread = threading.Thread(target=model.serve_forever, daemon=True)
        thread.start()
        config = {
            "model": "openai/gpt-4o",
            "max_steps": 5,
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
        (work / "config.yaml").write_text(json.dumps(config), encoding="utf-8")
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        token = secrets.token_hex(20)
        url = f"http://127.0.0.1:{port}"
        env = {
            k: v
            for k, v in os.environ.items()
            if k in ("PATH", "SYSTEMROOT", "SystemRoot", "TEMP", "TMP", "LANG")
        }
        env.update(
            HOME=str(work),
            USERPROFILE=str(work),
            HOLMES_CONFIGPATH_DIR=str(work),
            HOLMES_API_KEY=token,
            OPENAI_API_KEY="local-test",
            LITELLM_LOCAL_MODEL_COST_MAP="True",
            DO_NOT_TRACK="1",
            ENABLED_BY_DEFAULT_TOOLSETS="",
            LOG_LEVEL="WARNING",
        )
        proc = subprocess.Popen(
            [
                str(binary),
                "-m",
                "uvicorn",
                script.stem + ":app",
                "--app-dir",
                str(script.parent),
                "--host",
                "127.0.0.1",
                "--port",
                str(port),
                "--log-level",
                "warning",
            ],
            env=env,
            cwd=work,
        )
        try:
            with httpx.Client(trust_env=False, timeout=1) as c:
                for _ in range(360):
                    if proc.poll() is not None:
                        raise RuntimeError("Upstream server exited during startup")
                    try:
                        if c.get(url + "/healthz").is_success:
                            break
                    except httpx.TransportError:
                        pass
                    time.sleep(0.25)
                else:
                    raise TimeoutError("HolmesGPT did not start")
            yield url, token, model
        finally:
            proc.terminate()
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()
            model.shutdown()
            thread.join()


def api_restart(cfg):
    """Submit samples through FastAPI and recover the same plan on a second app lifespan."""
    from unittest.mock import patch

    from fastapi.testclient import TestClient
    from pydantic import SecretStr

    import api.main as api

    approval = secrets.token_hex(20)
    cfg.approval_token = SecretStr(approval)
    cfg.aggregation_seconds = 1
    cfg.use_neo4j = False
    prefix = "/api/v1/incidents"
    with patch.object(api, "settings", cfg):
        with TestClient(api.app) as client:
            assert client.get("/").json()["holmes_configured"]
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
    env = Path(__file__).resolve().parents[1] / ".venv-holmes"
    executable = env / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    parser.add_argument("--python", type=Path, default=executable)
    parser.add_argument("--server", type=Path, default=env / "server.py")
    args = parser.parse_args()
    if not __debug__:
        parser.error("Run without -O so that integration assertions are enabled")
    if not args.python.is_file() or not args.server.is_file():
        parser.error("Install HolmesGPT 0.49.0 and server.py as described in docs/holmesgpt.md")
    with tempfile.TemporaryDirectory() as directory:
        work = Path(directory)
        with server(args.python.absolute(), args.server.resolve(), work) as (
            url,
            token,
            model,
        ):
            sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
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
                    holmes_url=url,
                    holmes_api_key=token,
                    holmes_min_confidence=0.7,
                    aggregation_seconds=60,
                    blast_radius_max_percent=0.2,
                )
                result = asyncio.run(run(db, choice, live=True, config=cfg))
                assert result.status == expected, result.status
                assert result.rca_event.metadata["status"] == "confirmed"
                assert result.rca_event.evidence[-1]["tool"] == TOOL
            api_restart(cfg.model_copy(update={"state_db": str(work / "api.sqlite")}))
            assert model.turns == ["tool_calls", "stop"] * 4, model.turns
            assert model.queries == [QUERY] * 4, model.queries
            print(
                "HolmesGPT integration passed",
                len(model.queries),
                "PromQL queries",
                model.turns,
            )


if __name__ == "__main__":
    main()
