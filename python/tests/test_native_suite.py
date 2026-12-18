"""Offline checks for the upstream corpus. These tests do not run any fault scenarios."""

import hashlib
import io
import json
from unittest.mock import Mock

import pytest

from evaluation import native_suite as suite


def test_inventory_and_reference():
    counts = {"test_ask_holmes": 294, "compaction": 7, "test_holmes_checks": 6}
    for directory, expected in counts.items():
        assert len(list((suite.FIXTURES / directory).glob("*/test_case.yaml"))) == expected
    assert len(list(suite.FIXTURES.rglob("test_case.yaml"))) == sum(counts.values())
    assert len(suite.ASSETS) == 24
    ignores = (suite.UPSTREAM.parents[1] / ".gitignore").read_text().splitlines()
    for path in suite.ASSETS:
        assert not path.endswith("test_case.yaml")
        assert "/third_party/holmesgpt/tests/llm/fixtures/" + path in ignores

    baseline = json.loads((suite.HERE / "deepseek-reference.json").read_text(encoding="utf-8"))
    assert baseline["scope"] == "upstream_fast_benchmark"
    assert suite.REVISION in baseline["source"]
    assert len(baseline["case_ids"]) == len(set(baseline["case_ids"])) == 22
    assert baseline["passed"] + baseline["failed"] + baseline["skipped_or_error"] == 22
    for name in baseline["case_ids"]:
        assert (suite.FIXTURES / "test_ask_holmes" / name.split("[")[0] / "test_case.yaml").is_file()


def test_local_fixture_cache(tmp_path, monkeypatch):
    data = b"fixture sample"
    digest = hashlib.sha256(data).hexdigest()
    fetch = Mock(return_value=io.BytesIO(data))
    monkeypatch.setattr(suite, "urlopen", fetch)
    name = "example/input.txt"
    assert suite.prepare_asset(tmp_path, name, digest)
    assert (tmp_path / name).read_bytes() == data
    assert not suite.prepare_asset(tmp_path, name, digest)
    fetch.assert_called_once_with(suite.ORIGIN + name, timeout=40)
    (tmp_path / name).write_bytes(b"local edits")
    with pytest.raises(ValueError, match="overwrite"):
        suite.prepare_asset(tmp_path, name, digest)
    assert (tmp_path / name).read_bytes() == b"local edits"


def test_reject_unverified_files_and_out_of_tree_paths(tmp_path, monkeypatch):
    fetch = Mock(return_value=io.BytesIO(b"truncated"))
    monkeypatch.setattr(suite, "urlopen", fetch)
    with pytest.raises(ValueError, match="Unsafe"):
        suite.prepare_asset(tmp_path, "../outside", "no")
    fetch.assert_not_called()
    with pytest.raises(ValueError, match="integrity"):
        suite.prepare_asset(tmp_path, "file", "no")
    assert not (tmp_path / "file").exists()


def test_collection_cannot_execute_live_scenarios(tmp_path, monkeypatch):
    cmd = Mock(return_value=0)
    monkeypatch.setattr(suite, "prepare_assets", lambda: 0)
    monkeypatch.setattr(suite.subprocess, "call", cmd)
    for name in ["PYTEST_ADDOPTS", "OPENAI_API_KEY", "KUBECONFIG", "RUN_LIVE"]:
        monkeypatch.setenv(name, "untrusted")
    assert suite.collect(tmp_path / "python") == 0
    assert "--collect-only" in cmd.call_args.args[0]
    assert cmd.call_args.kwargs["cwd"] == suite.UPSTREAM
    env = cmd.call_args.kwargs["env"]
    assert "untrusted" not in env.values()
    assert env["ENABLE_TELEMETRY"] == "false"
