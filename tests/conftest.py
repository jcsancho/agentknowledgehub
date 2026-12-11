"""Safety net: no test reaches the real GitHub CLI or launchd. Tests that need them replace these again."""
import subprocess

import pytest

from agentknowledgehub import share, sync


@pytest.fixture(autouse=True)
def _offline(tmp_path, monkeypatch):
    monkeypatch.setattr(share, "_gh", lambda *a: subprocess.CompletedProcess(a, 1, "", "not logged in (test)"))
    monkeypatch.setattr(sync, "_launchctl", lambda *a: subprocess.CompletedProcess(a, 0, "", ""))
    monkeypatch.setenv("AGENTKNOWLEDGEHUB_LAUNCHAGENTS", str(tmp_path / "LaunchAgents"))
