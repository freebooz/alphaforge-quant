"""Bridge polling tests use no credentials, live services or real task claims."""

import subprocess
from types import SimpleNamespace

import pytest

from automation import executor


def test_idle_polls_cache_cli_features_but_not_auth(monkeypatch, tmp_path):
    monkeypatch.setattr(executor, "RUNTIME", tmp_path)
    monkeypatch.setattr(executor, "resources", lambda: {})
    commands = []
    requests = []
    clock = [0]
    monkeypatch.setattr(executor.time, "monotonic", lambda: clock[0])

    def fake(cmd, **opts):
        assert opts["creationflags"] == executor.NO_WINDOW
        commands.append(cmd[1])
        output = {"exec": " ".join(executor.OPTIONS), "--version": "v1",
                  "login": "Logged in using ChatGPT"}
        return SimpleNamespace(stdout=output[cmd[1]].encode(), stderr=b"", returncode=0)

    monkeypatch.setattr(executor.subprocess, "run", fake)
    runner = executor.AgentExecutor(requests.append)
    runner.exe = "codex"
    for i in range(10):
        clock[0] = i * 30
        assert not runner.run_once()
    assert commands.count("login") == 10
    assert commands.count("exec") == commands.count("--version") == 1
    assert all(r["auth"] == "AVAILABLE" for r in requests)
    clock[0] = 300
    runner.run_once()
    assert commands.count("exec") == commands.count("--version") == 2


def test_bridge_error_codes_and_backoff(monkeypatch):
    def offline(*args, **kwargs):
        assert kwargs["creationflags"] == executor.NO_WINDOW
        return SimpleNamespace(returncode=1, stderr=b'service "scheduler" is not running')

    monkeypatch.setattr(executor.subprocess, "run", offline)
    with pytest.raises(RuntimeError, match="SCHEDULER_NOT_RUNNING"):
        executor.dispatch({"op": "claim"})
    assert executor.retry_reason(subprocess.TimeoutExpired(["private"], 60)) == "TIMEOUT_60s"
    assert executor.retry_reason(RuntimeError("sensitive details")) == "RuntimeError"
    assert [executor.retry_delay(n) for n in (1, 2, 3, 1000)] == [30, 60, 120, 120]


def test_handover_waits_only_for_held_lock(tmp_path, monkeypatch):
    directory = tmp_path / "agent-service"
    directory.mkdir()
    assert not executor.service_updating(directory)
    lock = tmp_path / "service-update.lock"
    lock.touch()
    assert not executor.service_updating(directory)

    def exclusive(*args, **kwargs):
        raise PermissionError()

    with monkeypatch.context() as patch:
        patch.setattr(type(lock), "open", exclusive)
        assert executor.service_updating(directory)
    assert not executor.service_updating(directory)
