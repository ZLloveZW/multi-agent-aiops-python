"""Run the three-agent incident response sandbox locally."""

import argparse
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import venv
from pathlib import Path

from python.integration.rca_runtime import config_directory, local_engine, stop

ROOT = Path(__file__).resolve().parent
APP = ROOT / "python"
EXE = Path("Scripts/python.exe" if os.name == "nt" else "bin/python")
AIOPS = APP / ".venv" / EXE
RCA_PYTHON = APP / ".venv-rca" / EXE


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


def run_api(port, auto_skills=False, host="127.0.0.1"):
    config = config_directory()
    if not (config / "config.yaml").is_file():
        raise SystemExit(
            "Set AIOPS_RCA_CONFIG_DIR to the directory containing config.yaml. See docs/diagnosis.md"
        )
    engine_env = {k: v for k, v in os.environ.items() if not k.startswith("AIOPS_")}
    engine_env["HOLMES_CONFIGPATH_DIR"] = str(config)
    if engine_env.get("OPS_CMDB_FILE"):
        engine_env["OPS_CMDB_FILE"] = str(Path(engine_env["OPS_CMDB_FILE"]).expanduser().resolve(strict=True))
    engine_env.pop("OPS_SKILL_TEMPORARY_DEMO", None)
    if auto_skills:
        engine_env["OPS_LEARNED_SKILLS"] = str(config / "learned-skills")
    else:
        engine_env.pop("OPS_LEARNED_SKILLS", None)
    engine_env.setdefault("LOG_LEVEL", "WARNING")
    workers = int(os.environ.get("AIOPS_HOLMES_CONCURRENCY", "3"))
    with local_engine(RCA_PYTHON, config, engine_env, concurrency=workers) as (address, token, engine):
        # Keep model credentials in the diagnosis process. Never use an external URL for local runs.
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
        env.pop("AIOPS_HOLMES_URL", None)
        env.pop("AIOPS_HOLMES_API_KEY", None)
        env.update(AIOPS_RCA_CHANNEL=address, AIOPS_RCA_CHANNEL_KEY=token, AIOPS_AUTO_SKILLS=str(auto_skills))
        api = subprocess.Popen(
            [
                str(AIOPS),
                "-m",
                "uvicorn",
                "api.main:app",
                "--host",
                host,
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
                    raise SystemExit("Local diagnosis stopped, shutting down the API")
                time.sleep(0.25)
            return api.returncode
        finally:
            stop(api)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument(
        "--setup",
        action="store_true",
        help="Install the application and diagnosis engine in separate virtual environments",
    )
    p.add_argument(
        "--serve",
        action="store_true",
        help="Run the API with your configured model and tools instead of the local smoke test",
    )
    p.add_argument(
        "--collect-evals",
        action="store_true",
        help="Prepare pinned upstream fixtures locally and list native pytest cases without running them",
    )
    p.add_argument(
        "--eval", action="store_true", help="Run RCA evaluations on an isolated set of synthetic incidents"
    )
    p.add_argument(
        "--live",
        action="store_true",
        help="With --eval only, call paid OpenAI models for diagnosis and judging",
    )
    p.add_argument("--demo", choices=["approve", "reject", "rollback"],
                   help="Replay one incident using only the lightweight application environment")
    p.add_argument("--compare", action="store_true", help="With --eval, repeat without project Skills")
    p.add_argument("--auto-skills", action="store_true", help="Stage Skill candidates for review with --serve")
    p.add_argument("--skill-demo", action="store_true", help="Exercise three disclosure levels, create and patch offline")
    p.add_argument("--evolve-skills", action="store_true", help="Generate and replay Skill changes locally")
    p.add_argument("--export-skills", type=Path, help="Export a replayed catalog for review")
    p.add_argument("--candidates", type=Path, help="Replay an existing review inbox against active Skills")
    p.add_argument("--scenarios", type=Path, help="Use custom synthetic Skill replay scenarios")
    p.add_argument("--report", type=Path, help="Save evaluation results as JSON")
    p.add_argument("--host", default="127.0.0.1", choices=["127.0.0.1", "0.0.0.0"],
                   help="Use 0.0.0.0 only inside an isolated container network")
    p.add_argument("--port", type=int, default=8000, help="AIOps API port in --serve mode")
    args = p.parse_args()
    if args.auto_skills and not args.serve:
        p.error("--auto-skills requires --serve")
    if args.compare and not args.eval:
        p.error("--compare requires --eval")
    if args.live and not args.eval:
        p.error("--live requires --eval")
    if args.report and not (args.eval or args.evolve_skills or args.skill_demo):
        p.error("--report requires --eval, --evolve-skills or --skill-demo")
    if (args.export_skills or args.candidates or args.scenarios) and not args.evolve_skills:
        p.error("Skill options require --evolve-skills")
    if sum((args.eval, args.serve, args.collect_evals, args.evolve_skills, args.skill_demo, bool(args.demo))) > 1:
        p.error("Choose one run mode")
    if args.live and not os.getenv("OPENAI_API_KEY", "").strip():
        p.error("Live evaluation needs OPENAI_API_KEY. Omit --live to run with local fixtures.")
    if args.setup:
        install(AIOPS, "-r", "python/requirements-core.txt")
        if not args.demo:
            install(RCA_PYTHON, "-e", "third_party/rca-engine")
        if args.eval or args.collect_evals:
            install(RCA_PYTHON, "-r", "python/evaluation/requirements.txt")
    if args.demo:
        if not AIOPS.is_file():
            p.error("Use --setup with --demo on the first run")
        env = {k: v for k, v in os.environ.items() if not k.startswith("AIOPS_")}
        with tempfile.TemporaryDirectory() as work:
            return subprocess.call([str(AIOPS), str(APP / "demo.py"), args.demo], cwd=work, env=env)
    if not AIOPS.is_file() or not RCA_PYTHON.is_file():
        p.error("Run python run_three_agents.py --setup with Python 3.12 first")
    if args.skill_demo:
        cmd = [str(AIOPS), "-m", "evaluation.skill_demo", str(RCA_PYTHON)]
        if args.report:
            if args.report.exists() or args.report.suffix.lower() != ".json":
                p.error("Choose a new .json report")
            cmd.append(str(args.report.absolute()))
        return subprocess.call(cmd, cwd=APP)
    if args.evolve_skills:
        cmd = [str(AIOPS), "-m", "evaluation.skill_replay", "--python", str(RCA_PYTHON)]
        for option in ("export_skills", "report", "candidates", "scenarios"):
            if value := getattr(args, option):
                cmd.extend(["--" + option.replace("_", "-"), str(value.absolute())])
        return subprocess.call(cmd, cwd=APP)
    if args.collect_evals:
        from python.evaluation.native_suite import collect

        return collect(RCA_PYTHON)
    if args.eval:
        cmd = [str(AIOPS), "-m", "evaluation.run", "--python", str(RCA_PYTHON)]
        if args.live:
            cmd.append("--live")
        if args.compare:
            cmd.append("--compare")
        if args.report:
            cmd.extend(["--report", str(args.report.absolute())])
        return subprocess.call(cmd, cwd=APP)
    if args.serve:
        return run_api(args.port, args.auto_skills, args.host)
    print(
        "本地联调模式，使用本地诊断引擎、测试模型、只读 MCP、模拟指标与日志、CMDB 快照和 SQLite 沙箱。",
        flush=True,
    )
    return subprocess.call([str(AIOPS), "integration/rca_smoke.py"], cwd=APP)


if __name__ == "__main__":
    signal.signal(signal.SIGTERM, signal.default_int_handler)
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        sys.exit(130)
