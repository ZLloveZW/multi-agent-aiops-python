import sys
from contextlib import nullcontext
from pathlib import Path
from unittest.mock import Mock

import pytest
from integration import rca_runtime as runtime


def test_missing_vendored_source_never_falls_back_to_a_wheel(tmp_path, monkeypatch):
    monkeypatch.setattr(runtime, "SOURCE", tmp_path)
    with pytest.raises(FileNotFoundError):
        runtime.serve(5050)
    assert str(tmp_path) not in sys.path


def test_startup_failure_stops_before_the_api_is_started(tmp_path, monkeypatch):
    proc = Mock()
    proc.poll.return_value = 1
    popen = Mock(return_value=proc)
    monkeypatch.setattr(runtime.subprocess, "Popen", popen)
    with (
        pytest.raises(RuntimeError, match="before startup"),
        runtime.compatibility_server(sys.executable, tmp_path, {}),
    ):
        pytest.fail("A failed server must not be used for diagnosis")
    proc.wait.assert_called_once()


def test_isolated_source_process_and_cleanup_on_error(tmp_path, monkeypatch):
    proc = Mock()
    proc.poll.return_value = None
    popen = Mock(return_value=proc)
    client = Mock()
    client.open.return_value = nullcontext(Mock(status=200))
    monkeypatch.setattr(runtime.subprocess, "Popen", popen)
    monkeypatch.setattr(runtime, "build_opener", lambda *_: client)
    env = {"HOLMES_API_KEY": "old", "ENABLED_BY_DEFAULT_TOOLSETS": "internet"}
    with (
        pytest.raises(ValueError, match="cancel"),
        runtime.compatibility_server(sys.executable, tmp_path, env) as (url, token, _),
    ):
        args = popen.call_args.args[0]
        settings = popen.call_args.kwargs["env"]
        assert args[1:3] == ["-I", str(Path(runtime.__file__).resolve())]
        assert url.startswith("http://127.0.0.1:")
        assert settings["HOLMES_API_KEY"] == token and token != "old" and token not in args
        assert settings["ENABLED_BY_DEFAULT_TOOLSETS"] == ""
        assert settings["ENABLE_ADMIN_API"] == "false"
        assert env["HOLMES_API_KEY"] == "old"
        raise ValueError("cancel")
    proc.terminate.assert_called_once()
    proc.wait.assert_called_once()
