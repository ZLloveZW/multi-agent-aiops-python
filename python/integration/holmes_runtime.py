"""Start the vendored HolmesGPT server in its own interpreter on loopback."""

import argparse
import os
import secrets
import socket
import subprocess
import sys
import time
from contextlib import contextmanager
from pathlib import Path
from urllib.error import URLError
from urllib.request import ProxyHandler, build_opener

SOURCE = Path(__file__).resolve().parents[2] / "third_party" / "holmesgpt"


def configure_investigation(config, *, managed=False):
    # The launcher owns paths and credentials. A model can only provide typed tool arguments.
    skills = Path(__file__).resolve().parents[1] / "skills"
    if root := os.getenv("OPS_SKILLS_DIR"):
        skills = Path(root).resolve(strict=True)
    if not managed and str(skills) not in config.custom_skill_paths:
        config.custom_skill_paths.append(str(skills))
    env = {}
    for kind in ("LOKI", "PROMETHEUS"):
        url = os.getenv(f"OPS_{kind}_URL")
        if url:
            env[f"OPS_{kind}_URL"] = url
            if token := os.getenv(f"OPS_{kind}_TOKEN"):
                env[f"OPS_{kind}_TOKEN"] = token
    if snapshot := os.getenv("OPS_CMDB_FILE"):
        env["OPS_CMDB_FILE"] = str(Path(snapshot).expanduser().resolve(strict=True))
    if not env:
        return
    servers = dict(config.mcp_servers or {})
    if "aiops-observations" in servers:
        raise ValueError("Duplicate aiops-observations MCP server")
    servers["aiops-observations"] = {
        "description": "Read-only, bounded service metrics, logs and deployment inventory",
        "enabled": True,
        "tags": ["core"],
        "config": {
            "mode": "stdio",
            "command": sys.executable,
            "args": ["-I", str(Path(__file__).with_name("ops_mcp.py").resolve())],
            "env": env,
        },
    }
    config.mcp_servers = servers


def serve(port):
    # Keep the upstream module and its relative assets together, even if a wheel is installed.
    for name in ("server.py", "holmes/__init__.py", "holmes/core/tool_calling_llm.py"):
        if not (SOURCE / name).is_file():
            raise FileNotFoundError(SOURCE / name)
    sys.path.insert(0, str(SOURCE))
    import holmes
    import server
    import uvicorn

    for module, expected in ((server, "server.py"), (holmes, "holmes/__init__.py")):
        if Path(module.__file__).resolve() != SOURCE / expected:
            raise RuntimeError(f"Unexpected module path for {module.__name__}")
    overlay = os.getenv("OPS_LEARNED_SKILLS")
    configure_investigation(server.config, managed=bool(overlay))
    if overlay:
        # Isolated interpreter (-I): expose only trusted project modules.
        project = Path(__file__).resolve().parents[1]
        sys.path.insert(1, str(project))
        from integration.skill_tools import register

        register(server, Path(os.getenv("OPS_SKILLS_DIR", project / "skills")), Path(overlay),
                 fixture=os.getenv("OPS_SKILL_TEMPORARY_DEMO") == "1")
    print(f"HolmesGPT source loaded from {SOURCE}", flush=True)
    uvicorn.run(server.app, host="127.0.0.1", port=port, log_level="warning")


def stop(proc):
    if proc.poll() is None:
        proc.terminate()
    try:
        proc.wait(timeout=10)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait()


@contextmanager
def local_holmes(binary, work, env, *, script=None):
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    url = f"http://127.0.0.1:{port}"
    token = secrets.token_hex(32)
    args = [str(binary), "-I", str(Path(__file__).resolve()), "--port", str(port)]
    if script is not None:
        # The compatibility path must register the same skills and MCP tools as the pinned source.
        if script.name != "server.py":
            raise ValueError("Expected a HolmesGPT checkout with server.py")
        args.extend(["--source", str(script.resolve().parent)])
    proc = subprocess.Popen(
        args,
        cwd=work,
        env={
            **env,
            "HOLMES_API_KEY": token,
            "ENABLED_BY_DEFAULT_TOOLSETS": "",
            "ENABLE_TELEMETRY": "false",
            "ENABLE_ADMIN_API": "false",
        },
    )
    try:
        client = build_opener(ProxyHandler({}))
        deadline = time.monotonic() + 90
        while time.monotonic() < deadline:
            if proc.poll() is not None:
                raise RuntimeError("HolmesGPT exited before startup completed")
            try:
                with client.open(url + "/healthz", timeout=1) as response:
                    if response.status == 200:
                        break
            except (URLError, OSError):
                pass
            time.sleep(0.25)
        else:
            raise TimeoutError("HolmesGPT did not start in 90 seconds")
        yield url, token, proc
    finally:
        stop(proc)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=5050)
    parser.add_argument("--source", type=Path, default=SOURCE)
    args = parser.parse_args()
    SOURCE = args.source.resolve()
    if not os.environ.get("HOLMES_API_KEY", "").strip():
        parser.error("Set HOLMES_API_KEY before starting the standalone service")
    serve(args.port)
