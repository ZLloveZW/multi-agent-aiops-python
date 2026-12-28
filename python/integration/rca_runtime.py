"""Start the vendored diagnosis engine in an isolated Python interpreter."""

import argparse
import logging
import os
import secrets
import socket
import subprocess
import sys
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path
from urllib.error import URLError
from urllib.request import ProxyHandler, build_opener

SOURCE = Path(__file__).resolve().parents[2] / "third_party" / "rca-engine"


def config_directory():
    """Share configuration and Skill review storage between launcher and review CLI."""
    directory = os.getenv("AIOPS_RCA_CONFIG_DIR") or os.getenv("HOLMES_CONFIGPATH_DIR") or "~/.holmes"
    return Path(directory).expanduser().resolve()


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


def run_native():
    """Resolve the library from this checkout, independently of installed wheels."""
    key = os.environ.pop("RCA_CHANNEL_KEY")
    address = os.environ.pop("RCA_CHANNEL")
    ready = os.environ.pop("RCA_CHANNEL_READY")
    concurrency = int(os.environ.pop("RCA_WORKERS"))
    if not key or not 1 <= concurrency <= 16:
        raise ValueError("invalid local diagnosis configuration")
    logging.basicConfig(level=os.environ.get("LOG_LEVEL", "WARNING"))
    sys.path[:0] = [str(SOURCE), str(Path(__file__).resolve().parents[1])]
    import holmes

    if Path(holmes.__file__).resolve() != SOURCE / "holmes/__init__.py":
        raise RuntimeError("Unexpected diagnostic library path")
    from integration.engine_channel import listen
    from integration.native_engine import NativeEngine

    engine = NativeEngine(configure_investigation)
    if "server" in sys.modules:
        raise RuntimeError("The local worker must not load the HTTP application")
    listen(address, key, ready, engine.investigate, concurrency)


@contextmanager
def local_engine(binary, work, env, *, concurrency=3):
    """Use local IPC, with loopback for hosts that disallow Unix sockets."""
    for name in ("holmes/__init__.py", "holmes/core/tool_calling_llm.py"):
        if not (SOURCE / name).is_file():
            raise FileNotFoundError(SOURCE / name)
    with tempfile.TemporaryDirectory(prefix="rca-") as directory:
        ready = Path(directory) / "ready"
        address = (
            r"\\.\pipe\aiops-" + secrets.token_hex(16)
            if os.name == "nt" else str(Path(directory) / "worker.sock")
        )
        if os.name != "nt":
            try:
                with socket.socket(socket.AF_UNIX):
                    pass
            except OSError:
                address = "127.0.0.1:0"
        token = secrets.token_hex(32)
        proc = subprocess.Popen(
            [str(binary), "-I", str(Path(__file__).resolve()), "--native"],
            cwd=work,
            env={
                **env,
                "RCA_CHANNEL": address,
                "RCA_CHANNEL_KEY": token,
                "RCA_CHANNEL_READY": str(ready),
                "RCA_WORKERS": str(concurrency),
                "ENABLED_BY_DEFAULT_TOOLSETS": "",
                "ENABLE_TELEMETRY": "false",
                "ENABLE_ADMIN_API": "false",
            },
        )
        try:
            deadline = time.monotonic() + 90
            while not ready.exists():
                if proc.poll() is not None:
                    raise RuntimeError("Local diagnosis stopped before startup completed")
                if time.monotonic() >= deadline:
                    raise TimeoutError("Local diagnosis did not start in 90 seconds")
                time.sleep(0.1)
            yield ready.read_text(encoding="utf-8"), token, proc
        finally:
            stop(proc)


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
    print("Starting the optional HTTP compatibility service", flush=True)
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
def compatibility_server(binary, work, env, *, script=None):
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    url = f"http://127.0.0.1:{port}"
    token = secrets.token_hex(32)
    args = [str(binary), "-I", str(Path(__file__).resolve()), "--port", str(port)]
    if script is not None:
        # The compatibility path must register the same skills and MCP tools as the pinned source.
        if script.name != "server.py":
            raise ValueError("Expected a compatible source checkout with server.py")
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
                raise RuntimeError("Compatibility service exited before startup completed")
            try:
                with client.open(url + "/healthz", timeout=1) as response:
                    if response.status == 200:
                        break
            except (URLError, OSError):
                pass
            time.sleep(0.25)
        else:
            raise TimeoutError("Compatibility service did not start in 90 seconds")
        yield url, token, proc
    finally:
        stop(proc)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--native", action="store_true", help="Use the local diagnosis channel created by the launcher")
    parser.add_argument("--port", type=int, default=5050)
    parser.add_argument("--source", type=Path, default=SOURCE)
    args = parser.parse_args()
    SOURCE = args.source.resolve()
    if args.native:
        run_native()
        sys.exit(0)
    if not os.environ.get("HOLMES_API_KEY", "").strip():
        parser.error("Set HOLMES_API_KEY before starting the standalone service")
    serve(args.port)
