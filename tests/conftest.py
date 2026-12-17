from unittest.mock import AsyncMock

import pytest

from afanasy_mcp.client import AfanasyClient, Settings
from afanasy_mcp.server import create_server


@pytest.fixture(autouse=True)
def clear_settings(monkeypatch):
    for name in ("HOST", "PORT", "TIMEOUT", "READ_ONLY"):
        monkeypatch.delenv(f"AFANASY_{name}", raising=False)


@pytest.fixture
def request_get(monkeypatch):
    mock = AsyncMock()
    monkeypatch.setattr(AfanasyClient, "get", mock)
    return mock


@pytest.fixture
def invoke(request_get):
    api = create_server(AfanasyClient(Settings()))

    async def run(tool, **kwargs):
        _, data = await api.call_tool(tool, kwargs)
        return data

    return run
