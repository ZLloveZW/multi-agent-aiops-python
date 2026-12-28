"""Exercise the local RCA boundary without installing the inference environment."""

import json
import secrets
import subprocess
import sys
import time
from multiprocessing import AuthenticationError
from pathlib import Path
from unittest.mock import MagicMock

import httpx
import pytest
from config.settings import Settings
from core.holmes import HolmesClient, InvestigationError
from integration import engine_channel, holmes_runtime
from integration.replay import example


@pytest.fixture
def local(monkeypatch):
    def unexpected_http(*args, **kwargs):
        pytest.fail("A local investigation must not use the HTTP transport")

    monkeypatch.setattr(httpx, "AsyncClient", unexpected_http)
    return Settings(
        _env_file=None,
        holmes_url="https://unused.invalid",
        rca_channel="local-test",
        rca_channel_key="test-only",
    )


@pytest.mark.asyncio
async def test_local_transport_precedes_external_url(local, monkeypatch):
    def investigate(address, secret, payload, timeout):
        assert (address, secret, timeout) == ("local-test", "test-only", local.holmes_timeout)
        assert json.loads(payload["ask"]) == {"service": "订单"}
        assert payload["response_format"]["json_schema"]["strict"]
        assert not payload["stream"]
        return example()

    monkeypatch.setattr(engine_channel, "request", investigate)
    report, calls = await HolmesClient(local).investigate({"service": "订单"})
    assert local.rca_transport == "local"
    assert report.status == "confirmed"
    assert calls == example()["tool_calls"]


@pytest.mark.asyncio
@pytest.mark.parametrize("field", ["rca_channel", "rca_channel_key"])
async def test_incomplete_channel_never_falls_back(local, field):
    setattr(local, field, None)
    assert local.rca_transport == "incomplete"
    with pytest.raises(InvestigationError, match="^local_diagnosis_unavailable$"):
        await HolmesClient(local).investigate({})


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("result", "reason"),
    [
        (AuthenticationError("secret"), "local_diagnosis_unavailable"),
        (EOFError(), "local_diagnosis_unavailable"),
        (TimeoutError(), "holmes_timeout"),
        ({"channel_error": "upstream secret"}, "local_diagnosis_failed"),
        ({"channel_error": "local_diagnosis_busy"}, "local_diagnosis_busy"),
        ({"channel_error": "response_too_large"}, "response_too_large"),
        ([], "invalid_response"),
        ({"analysis": "{}"}, "invalid_response"),
        ({**example(), "pending_approvals": ["blocked"]}, "tool_approval_required"),
    ],
)
async def test_local_failure_is_terminal_and_sanitized(local, monkeypatch, result, reason):
    def investigate(*args):
        if isinstance(result, Exception):
            raise result
        return result

    monkeypatch.setattr(engine_channel, "request", investigate)
    with pytest.raises(InvestigationError) as failure:
        await HolmesClient(local).investigate({})
    assert str(failure.value) == reason


def test_worker_returns_a_bounded_json_error(monkeypatch, caplog):
    monkeypatch.setattr(engine_channel, "RESPONSE_LIMIT", 80)
    conn = MagicMock()
    conn.recv_bytes.return_value = b"{}"
    engine_channel.respond(conn, lambda payload: {"value": "x" * 100})
    assert json.loads(conn.send_bytes.call_args.args[0]) == {"channel_error": "response_too_large"}

    def fail(payload):
        raise RuntimeError("private-model-data")

    engine_channel.respond(conn, fail)
    assert json.loads(conn.send_bytes.call_args.args[0]) == {"channel_error": "local_diagnosis_failed"}
    assert "private-model-data" not in caplog.text


def test_authenticated_channel_rejects_wrong_key_and_recovers(tmp_path):
    marker = tmp_path / "ready"
    token = secrets.token_hex(32)
    command = (
        "from integration.engine_channel import listen\n"
        "import sys\n"
        "listen('127.0.0.1:0', sys.stdin.readline().strip(), sys.argv[1], lambda data: data, 2)"
    )
    worker = subprocess.Popen(
        [sys.executable, "-c", command, str(marker)],
        cwd=Path(engine_channel.__file__).resolve().parents[1],
        stdin=subprocess.PIPE,
        text=True,
    )
    try:
        worker.stdin.write(token + "\n")
        worker.stdin.close()
        deadline = time.monotonic() + 10
        while not marker.exists():
            assert worker.poll() is None and time.monotonic() < deadline
            time.sleep(0.02)
        address = marker.read_text(encoding="utf-8")
        assert address.startswith("127.0.0.1:")
        with pytest.raises(AuthenticationError):
            engine_channel.request(address, "wrong", {}, 2)
        data = {"ask": "排查订单服务", "stream": False}
        assert engine_channel.request(address, token, data, 2) == data
        with pytest.raises(ValueError, match="oversized"):
            engine_channel.request(address, token, {"ask": "a" * engine_channel.REQUEST_LIMIT}, 2)
    finally:
        holmes_runtime.stop(worker)


def test_launch_and_review_share_config_directory(monkeypatch, tmp_path):
    monkeypatch.delenv("AIOPS_RCA_CONFIG_DIR", raising=False)
    monkeypatch.setenv("HOLMES_CONFIGPATH_DIR", str(tmp_path / "legacy"))
    assert holmes_runtime.config_directory() == tmp_path / "legacy"
    monkeypatch.setenv("AIOPS_RCA_CONFIG_DIR", str(tmp_path))
    assert holmes_runtime.config_directory() == tmp_path


def test_missing_source_prevents_worker_start(monkeypatch, tmp_path):
    monkeypatch.setattr(holmes_runtime, "SOURCE", tmp_path)
    with pytest.raises(FileNotFoundError), holmes_runtime.local_engine(sys.executable, tmp_path, {}):
        pytest.fail("Unexpected ready state")
