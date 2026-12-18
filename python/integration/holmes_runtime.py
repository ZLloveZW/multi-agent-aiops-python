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
    args = [str(binary), "-I"]
    if script is None:
        args += [str(Path(__file__).resolve()), "--port", str(port)]
    else:
        # Explicit override for testing a separate upstream checkout.
        args += [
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
        ]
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
    args = parser.parse_args()
    if not os.environ.get("HOLMES_API_KEY", "").strip():
        parser.error("Set HOLMES_API_KEY before starting the standalone service")
    serve(args.port)
