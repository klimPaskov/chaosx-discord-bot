"""Test isolation: never read the deployment's .env (the bot host runs the suite from the live checkout)."""

import os

import pytest

from chaosx_bot.config import Settings


@pytest.fixture(autouse=True)
def _isolate_settings_from_host_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(Settings.model_config, "env_file", None)
    for key in list(os.environ):
        if key.startswith("CHAOSX_FOCUS_MCP_"):
            monkeypatch.delenv(key, raising=False)
