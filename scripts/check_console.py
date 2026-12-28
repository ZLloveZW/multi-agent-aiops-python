"""Drive a disposable local sandbox using Playwright. No browser, data or API secrets are reused."""

import os
import secrets
import socket
import subprocess
import tempfile
import time
from pathlib import Path
from urllib.error import URLError
from urllib.request import ProxyHandler, build_opener

from playwright.sync_api import sync_playwright

APP = Path(__file__).resolve().parents[1] / "python"
PYTHON = APP / ".venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")


def check(browser, directory, approve):
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    token = secrets.token_hex(20)
    env = {
        k: v
        for k, v in os.environ.items()
        if k in {"PATH", "LANG", "SYSTEMROOT", "SystemRoot", "TMP", "TEMP"}
    }
    env.update(AIOPS_SEED_DEMO="true", AIOPS_APPROVAL_TOKEN=token, AIOPS_STATE_DB="session.sqlite")
    command = [
        str(PYTHON),
        "-m",
        "uvicorn",
        "api.main:app",
        "--app-dir",
        str(APP),
        "--port",
        str(port),
        "--host",
        "127.0.0.1",
        "--log-level",
        "error",
    ]
    process = subprocess.Popen(command, cwd=directory, env=env)
    url = f"http://127.0.0.1:{port}"
    page = browser.new_page(viewport={"width": 1400, "height": 960}, locale="zh-CN")
    page.set_default_timeout(10000)
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    try:
        client = build_opener(ProxyHandler({}))
        for _ in range(300):
            assert process.poll() is None
            try:
                with client.open(url + "/health", timeout=1) as response:
                    if response.status == 200:
                        break
            except URLError:
                time.sleep(0.1)
        page.goto(url + "/console/")
        page.get_by_text("批准方案").wait_for()
        page.get_by_text("调查过程").click()
        page.get_by_text("read_release_comparison").wait_for()
        page.get_by_text("查看拓扑").click()
        assert page.locator("#graph svg").count() == 1 and page.locator("#edges tr").count() > 1
        page.locator("[data-page=review]").click()
        page.get_by_text("诊断证据").click()
        if not approve:
            page.set_viewport_size({"width": 390, "height": 844})
        assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
        page.get_by_text("批准方案" if approve else "拒绝", exact=True).click()
        page.fill("#secret", "wrong")
        page.fill("#reason", "已核对聚合事件与旧版本")
        page.click("#confirm")
        page.wait_for_selector("#feedback:not([hidden])")
        assert not page.input_value("#secret")
        page.fill("#secret", token)
        page.click("#confirm")
        page.locator("#detail").get_by_text("已解决" if approve else "已拒绝", exact=True).wait_for()
        assert not page.input_value("#secret")
        assert not errors, errors
    finally:
        process.terminate()
        process.wait(timeout=15)
        page.close()


if __name__ == "__main__":
    with sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=os.getenv("CHROME_BIN"), headless=True)
        for approve in (True, False):
            with tempfile.TemporaryDirectory() as directory:
                check(browser, directory, approve)
        browser.close()
    print("Desktop approval and mobile rejection passed")
