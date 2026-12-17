import asyncio
import json
from unittest.mock import AsyncMock, Mock

import pytest
from pydantic import ValidationError

from afanasy_mcp.client import MAX_BODY, AfanasyClient, AfanasyError, Settings


@pytest.fixture(autouse=True)
def clear_settings(monkeypatch):
    for name in ("HOST", "PORT", "TIMEOUT", "READ_ONLY"):
        monkeypatch.delenv(f"AFANASY_{name}", raising=False)


def test_settings(monkeypatch):
    assert Settings().model_dump() == {
        "host": "127.0.0.1",
        "port": 51000,
        "timeout": 10,
        "read_only": True,
    }
    monkeypatch.setenv("AFANASY_HOST", "test.invalid")
    monkeypatch.setenv("AFANASY_PORT", "51001")
    monkeypatch.setenv("AFANASY_TIMEOUT", "0.5")
    monkeypatch.setenv("AFANASY_READ_ONLY", "false")
    assert Settings().model_dump() == {
        "host": "test.invalid",
        "port": 51001,
        "timeout": 0.5,
        "read_only": False,
    }


@pytest.mark.parametrize(
    "kw",
    [
        {"host": " "},
        {"port": 0},
        {"port": 65536},
        {"timeout": 0},
        {"timeout": "nan"},
        {"timeout": "inf"},
        {"read_only": "maybe"},
    ],
)
def test_bad_settings(kw):
    with pytest.raises(ValidationError):
        Settings(**kw)


def frame(body: bytes) -> bytes:
    return f"AFANASY {len(body)} JSON".encode() + body


@pytest.fixture
async def connection(monkeypatch):
    reader = asyncio.StreamReader()
    writer = Mock(spec=asyncio.StreamWriter)
    connect = AsyncMock(return_value=(reader, writer))
    monkeypatch.setattr(asyncio, "open_connection", connect)
    return reader, writer, connect


async def test_partial_reads_without_eof(connection):
    reader, writer, connect = connection
    payload = frame('{"jobs":[{"id":7,"name":"Scene 🎬"}]}'.encode())
    client = AfanasyClient(Settings(host="test.invalid", port=51100, timeout=1))
    query = asyncio.create_task(client.job(7, full=True))
    for byte in payload:
        reader.feed_data(bytes([byte]))
        await asyncio.sleep(0)
    assert await query == {"id": 7, "name": "Scene 🎬"}
    connect.assert_awaited_once_with("test.invalid", 51100)
    request = writer.write.call_args.args[0]
    header, body = request.split(b"JSON", 1)
    assert header == f"AFANASY {len(body)} ".encode()
    assert json.loads(body) == {"get": {"type": "jobs", "ids": [7], "mode": "full"}}
    writer.close.assert_called_once()
    writer.wait_closed.assert_awaited_once()


async def test_mixed_renderer_encoding_and_raw_control_characters(connection):
    reader, _, _ = connection
    # Keep a Cyrillic character in the CP1251 output alongside a UTF-8 job name.
    output = "Error \N{CYRILLIC CAPITAL LETTER ZHE}\n"
    body = '{"task":{"job_name":"Night 🌙","data":"'.encode() + output.encode("cp1251") + b'"}}'
    reader.feed_data(frame(body))
    result = await AfanasyClient(Settings()).get("jobs", mode="output")
    assert result["task"] == {"job_name": "Night 🌙", "data": output}


@pytest.mark.parametrize(
    ("payload", "message"),
    [
        (b"BAD 2 JSON{}", "header"),
        (b"AFANASY 0 JSON", "size"),
        (f"AFANASY {MAX_BODY + 1} JSON".encode(), "size"),
        (b"AFANASY 55 JSON{}", "Truncated"),
        (b"", "Truncated"),
        (frame(b"{"), "Invalid JSON"),
        (frame(b"[]"), "object"),
        (frame(b'{"info":{"kind":"error","text":"Invalid ID"}}'), "Invalid ID"),
        (frame(b'{"error":"Access denied"}'), "Access denied"),
        (frame(b'{"jobs":{}}'), "list of jobs"),
        (frame(b'{"jobs":[]}'), "not found"),
    ],
)
async def test_protocol_errors(connection, payload, message):
    reader, writer, _ = connection
    reader.feed_data(payload)
    reader.feed_eof()
    with pytest.raises(AfanasyError, match=message):
        await AfanasyClient(Settings()).job(7)
    writer.close.assert_called_once()


async def test_timeout_closes_socket(connection):
    reader, writer, _ = connection
    reader.feed_data(b"AFANASY 2 JSON{")
    with pytest.raises(AfanasyError, match="timed out"):
        await AfanasyClient(Settings(timeout=0.02)).rows("users")
    writer.close.assert_called_once()


async def test_connection_refused(connection):
    _, _, connect = connection
    connect.side_effect = ConnectionRefusedError()
    with pytest.raises(AfanasyError, match="127.0.0.1:51000"):
        await AfanasyClient(Settings()).rows("pools")
