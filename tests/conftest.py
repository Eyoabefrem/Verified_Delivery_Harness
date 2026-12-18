import os
import sys

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

import pytest


@pytest.fixture(autouse=True)
def _no_real_github(monkeypatch):
    """Tests never reach the real GitHub App, whatever .env holds."""
    for k in ("VDH_GH_APP_ID", "VDH_GH_APP_KEY_FILE", "VDH_GH_ORG"):
        monkeypatch.setenv(k, "")
    from harness.builder import github_app
    github_app.reset()
    yield
    github_app.reset()
