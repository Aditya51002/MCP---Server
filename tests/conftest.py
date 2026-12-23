import pytest

import core


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.fixture(autouse=True)
def clean_core(tmp_path, monkeypatch):
    monkeypatch.setenv("ONE_MCP_DB", str(tmp_path / "log.db"))
    monkeypatch.setattr(core, "ACTIONS", {})
    monkeypatch.setattr(core, "CONNECTORS", {})
    core._calls.clear()
