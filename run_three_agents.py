"""Run the three-agent sandbox locally with the vendored HolmesGPT runtime."""

import argparse
import os
import shutil
import signal
import subprocess
import sys
import time
import venv
from pathlib import Path

from python.integration.holmes_runtime import local_holmes, stop

ROOT = Path(__file__).resolve().parent
APP = ROOT / "python"
EXE = Path("Scripts/python.exe" if os.name == "nt" else "bin/python")
AIOPS = APP / ".venv" / EXE
HOLMES = APP / ".venv-holmes" / EXE


def install(binary, *requirements):
    base = binary.parents[1]
    if not binary.is_file():
        if base.exists() and any(base.iterdir()):
            raise SystemExit(f"Not an empty environment directory: {base}")
        venv.create(base, with_pip=True)
    if not (base / "pyvenv.cfg").is_file():
        raise SystemExit(f"Expected a virtual environment at {base}")
    uv = shutil.which("uv")
    cmd = [uv, "pip", "install", "--python", str(binary)] if uv else [str(binary), "-m", "pip", "install"]
    subprocess.run([*cmd, *requirements], cwd=ROOT, check=True)


def run_api(port):
    config = Path(os.environ.get("HOLMES_CONFIGPATH_DIR", "~/.holmes")).expanduser().resolve()
    if not (config / "config.yaml").is_file():
        raise SystemExit(
            "Set HOLMES_CONFIGPATH_DIR to the directory containing config.yaml. See docs/holmesgpt.md"
        )
    holmes_env = {k: v for k, v in os.environ.items() if not k.startswith("AIOPS_")}
    holmes_env["HOLMES_CONFIGPATH_DIR"] = str(config)
    holmes_env.setdefault("LOG_LEVEL", "WARNING")
    with local_holmes(HOLMES, config, holmes_env) as (url, token, engine):
        # Keep model credentials in the HolmesGPT process. Override the external URL for this run only.
        permitted = {
            "PATH",
            "SystemRoot",
            "SYSTEMROOT",
            "LANG",
            "TEMP",
            "TMP",
            "HOME",
            "USERPROFILE",
            "PYTHONUTF8",
        }
        env = {k: v for k, v in os.environ.items() if k in permitted or k.startswith("AIOPS_")}
        env.update(AIOPS_HOLMES_URL=url, AIOPS_HOLMES_API_KEY=token)
        api = subprocess.Popen(
            [
                str(AIOPS),
                "-m",
                "uvicorn",
                "api.main:app",
                "--host",
                "127.0.0.1",
                "--port",
                str(port),
                "--workers",
                "1",
            ],
            cwd=APP,
            env=env,
        )
        try:
            while api.poll() is None:
                if engine.poll() is not None:
                    raise SystemExit("HolmesGPT stopped, shutting down the local API")
                time.sleep(0.25)
            return api.returncode
        finally:
            stop(api)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument(
        "--setup",
        action="store_true",
        help="Install the project and HolmesGPT in separate virtual environments",
    )
    p.add_argument(
        "--serve",
        action="store_true",
        help="Run the API with your configured model and tools instead of the local smoke test",
    )
    p.add_argument("--port", type=int, default=8000, help="AIOps API port in --serve mode")
    args = p.parse_args()
    if args.setup:
        install(AIOPS, "-r", "python/requirements-core.txt")
        install(HOLMES, "-e", "third_party/holmesgpt")
    if not AIOPS.is_file() or not HOLMES.is_file():
        p.error("Run python run_three_agents.py --setup with Python 3.12 first")
    if args.serve:
        return run_api(args.port)
    print("本地联调模式，使用仓库内的 HolmesGPT 源码、测试模型、模拟 Prometheus 和 SQLite 沙箱。", flush=True)
    return subprocess.call([str(AIOPS), "integration/holmes_smoke.py"], cwd=APP)


if __name__ == "__main__":
    signal.signal(signal.SIGTERM, signal.default_int_handler)
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        sys.exit(130)
