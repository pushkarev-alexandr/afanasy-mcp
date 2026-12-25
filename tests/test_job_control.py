import asyncio
import json
from unittest.mock import AsyncMock, Mock

import pytest
from mcp.server.fastmcp.exceptions import ToolError
from pydantic import ValidationError

from afanasy_mcp.client import AfanasyClient, AfanasyError, Settings, current_user
from afanasy_mcp.server import create_server

OPERATIONS = ("pause", "stop", "start", "restart", "delete")
JOB = {"id": 8, "serial": 172, "user_name": "artist"}
ARGS = {"job_id": 8, "serial": 172}
ACK = {"info": {"kind": "log", "text": "Action processed."}}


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


async def test_controls_registered_only_in_write_mode(api):
    tools = await api.list_tools()
    controls = {t.name: t for t in tools if not t.annotations.readOnlyHint}
    assert len(tools) == 21
    assert set(controls) == {f"{op}_job" for op in OPERATIONS}
    for name, tool in controls.items():
        assert set(tool.inputSchema["properties"]) == set(tool.inputSchema["required"]) == set(ARGS)
        assert tool.annotations.destructiveHint == (
            name in {"stop_job", "restart_job", "delete_job"}
        )


@pytest.mark.parametrize("operation", OPERATIONS)
async def test_only_one_specific_action_after_owner_check(api, offline, operation):
    sent, replies = offline
    replies.extend([{"jobs": [JOB]}, ACK])
    _, result = await api.call_tool(f"{operation}_job", ARGS)
    assert result["acknowledged"] and result["operation"] == operation
    assert sent == [
        {"get": {"type": "jobs", "ids": [8]}},
        {
            "action": {
                "type": "jobs",
                "ids": [8],
                "operation": {"type": operation},
                "user_name": "artist",
                "host_name": "test-pc",
            }
        },
    ]


@pytest.mark.parametrize("operation", OPERATIONS)
async def test_read_only_rejects_direct_client_calls(operation, monkeypatch):
    connect = AsyncMock()
    monkeypatch.setattr(asyncio, "open_connection", connect)
    client = AfanasyClient(Settings())
    with pytest.raises(AfanasyError, match="AFANASY_READ_ONLY"):
        await client.control_job(operation, **ARGS)
    connect.assert_not_awaited()


@pytest.mark.parametrize("value", ["0", "no", "off", ""])
def test_read_only_rejects_ambiguous_values(monkeypatch, value):
    monkeypatch.setenv("AFANASY_READ_ONLY", value)
    with pytest.raises(ValidationError):
        Settings()


async def test_transport_refuses_actions_in_read_only_mode(monkeypatch):
    connect = AsyncMock()
    monkeypatch.setattr(asyncio, "open_connection", connect)
    monkeypatch.setenv("AFANASY_READ_ONLY", "true")
    client = AfanasyClient(Settings())
    with pytest.raises(AfanasyError, match="read-only"):
        await client._request({"action": {"type": "jobs"}})
    connect.assert_not_awaited()


def test_os_account_ignores_environment_overrides(monkeypatch):
    owner = current_user()
    for key in ("AF_USERNAME", "CGRU_USERNAME", "USERNAME", "LOGNAME", "USER"):
        monkeypatch.setenv(key, "some-other-account")
    assert current_user() == owner == owner.lower()


@pytest.mark.parametrize("operation", OPERATIONS)
async def test_cannot_override_owner_or_reuse_previous_check(api, offline, operation):
    sent, replies = offline
    replies.extend([{"jobs": [JOB]}, ACK, {"jobs": [{**JOB, "user_name": "other"}]}])
    await api.call_tool("pause_job", ARGS)
    with pytest.raises(ToolError, match="current OS user"):
        await api.call_tool(f"{operation}_job", ARGS)
    assert len(sent) == 3 and "get" in sent[-1]


@pytest.mark.parametrize(
    "jobs",
    [
        [],
        [JOB, JOB],
        [{**JOB, "id": 9}],
        [{**JOB, "serial": 173}],
        [{"id": 8, "serial": 172}],
        [{"id": 8, "user_name": "artist"}],
        [{**JOB, "locked": True}],
        [{**JOB, "user_name": "Artist"}],
    ],
)
async def test_unsafe_targets_are_rejected(api, offline, jobs):
    sent, replies = offline
    replies.append({"jobs": jobs})
    with pytest.raises(ToolError):
        await api.call_tool("delete_job", ARGS)
    assert sent == [{"get": {"type": "jobs", "ids": [8]}}]


@pytest.mark.parametrize(
    "args",
    [
        {"job_id": 8},
        {**ARGS, "job_id": 1},
        {**ARGS, "job_id": -1},
        {**ARGS, "job_id": 2**31},
        {**ARGS, "serial": 0},
        {**ARGS, "serial": True},
    ],
)
async def test_invalid_args_never_reach_farm(api, offline, args):
    with pytest.raises(ToolError):
        await api.call_tool("delete_job", args)
    assert not offline[0]


async def test_unknown_action_never_reaches_farm(offline):
    client = AfanasyClient(Settings(read_only=False))
    with pytest.raises(AfanasyError, match="Unsupported"):
        await client.control_job("restart_errors", **ARGS)
    assert not offline[0]


@pytest.mark.parametrize("reply", [None, {}, {"info": {"kind": "error", "text": "Denied"}}])
async def test_no_retry_or_false_success_after_failed_action(api, offline, reply):
    sent, replies = offline
    replies.extend([{"jobs": [JOB]}, reply])
    with pytest.raises(ToolError):
        await api.call_tool("restart_job", ARGS)
    assert len(sent) == 2 and "action" in sent[-1]
