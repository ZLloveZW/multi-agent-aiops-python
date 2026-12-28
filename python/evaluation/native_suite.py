"""Prepare the pinned upstream evaluation data and collect tests without executing scenarios."""

import hashlib
import json
import os
import subprocess
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.error import URLError
from urllib.request import urlopen

HERE = Path(__file__).resolve().parent
UPSTREAM = HERE.parents[1] / "third_party" / "rca-engine"
FIXTURES = UPSTREAM / "tests" / "llm" / "fixtures"
REVISION = "9b3654e2c05f10637bf9bb7cee6883762ed59b8d"
ORIGIN = f"https://raw.githubusercontent.com/HolmesGPT/holmesgpt/{REVISION}/tests/llm/fixtures/"
ASSETS = json.loads((HERE / "native-assets.json").read_text(encoding="utf-8"))
LIMIT = 1024 * 1024


def prepare_asset(root, name, digest):
    dest = root / name
    if dest.is_symlink() or not dest.resolve().is_relative_to(root.resolve()):
        raise ValueError(f"Unsafe fixture path: {name}")
    if dest.exists():
        if (
            not dest.is_file()
            or dest.stat().st_size > LIMIT
            or hashlib.sha256(dest.read_bytes()).hexdigest() != digest
        ):
            raise ValueError(f"Local attachment differs, refusing to overwrite: {name}")
        return False
    with urlopen(ORIGIN + name, timeout=40) as src:
        data = src.read(LIMIT + 1)
    if len(data) > LIMIT or hashlib.sha256(data).hexdigest() != digest:
        raise ValueError(f"Upstream attachment failed integrity check: {name}")
    dest.parent.mkdir(parents=True, exist_ok=True)
    with dest.open("xb") as dst:
        dst.write(data)
    return True


def prepare_assets():
    with ThreadPoolExecutor(max_workers=4) as pool:
        jobs = [pool.submit(prepare_asset, FIXTURES, name, digest) for name, digest in ASSETS.items()]
        return sum(job.result() for job in jobs)


def collect(binary):
    try:
        downloaded = prepare_assets()
    except (OSError, URLError, ValueError) as err:
        raise SystemExit(f"Could not prepare local fixtures: {err}") from err
    count = len(list(FIXTURES.glob("*/*/test_case.yaml")))
    print(
        f"{count} scenario definitions. {len(ASSETS)} local attachments verified ({downloaded} downloaded).",
        flush=True,
    )
    # Use a clean environment for collection. Never inherit model credentials,
    # pytest command-line overrides, user-specified clusters or deployment profiles.
    env = {
        k: v
        for k, v in os.environ.items()
        if k in ("PATH", "SystemRoot", "SYSTEMROOT", "TEMP", "TMP", "LANG")
    }
    with tempfile.TemporaryDirectory() as temp:
        env.update(
            HOME=temp,
            USERPROFILE=temp,
            KUBECONFIG=str(Path(temp) / "no-cluster"),
            DO_NOT_TRACK="1",
            ENABLE_TELEMETRY="false",
            LITELLM_LOCAL_MODEL_COST_MAP="True",
        )
        return subprocess.call(
            [str(binary), "-m", "pytest", "-o", "addopts=", "--collect-only", "-q", "tests/llm"],
            cwd=UPSTREAM,
            env=env,
        )
