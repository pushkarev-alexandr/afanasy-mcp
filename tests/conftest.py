import asyncio
import json
from unittest.mock import AsyncMock, Mock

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


@pytest.fixture
def offline(monkeypatch):
    """Capture outgoing TCP frames and provide one scripted reply per connection."""
    monkeypatch.setattr("afanasy_mcp.client.current_user", lambda: "artist")
    monkeypatch.setattr("socket.gethostname", lambda: "test-pc")
    sent = []
    replies = []

    def capture(frame):
        header, body = frame.split(b"JSON", 1)
        assert header == f"AFANASY {len(body)} ".encode()
        sent.append(json.loads(body))

    async def connect(host, port):
        reader = asyncio.StreamReader()
        reply = replies.pop(0)
        if reply is not None:
            data = json.dumps(reply).encode()
            reader.feed_data(f"AFANASY {len(data)} JSON".encode() + data)
        reader.feed_eof()
        writer = Mock(spec=asyncio.StreamWriter)
        writer.write.side_effect = capture
        return reader, writer

    monkeypatch.setattr(asyncio, "open_connection", connect)
    return sent, replies


@pytest.fixture
def api(offline, monkeypatch):
    monkeypatch.setenv("AFANASY_READ_ONLY", "false")
    return create_server(AfanasyClient(Settings()))
