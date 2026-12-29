import asyncio
from unittest.mock import AsyncMock

import pytest
from mcp.server.fastmcp.exceptions import ToolError
from pydantic import ValidationError

from afanasy_mcp.client import AfanasyClient, AfanasyError, Settings, current_user

OPERATIONS = ("pause", "stop", "start", "restart", "delete")
EXTRA_OPERATIONS = (
    "restart_errors",
    "restart_warnings",
    "restart_running",
    "restart_skipped",
    "restart_done",
    "restart_pause",
    "reset_trying_next_tasks",
    "reset_error_hosts",
)
JOB = {"id": 8, "serial": 172, "user_name": "artist"}
ARGS = {"job_id": 8, "serial": 172}
ACK = {"info": {"kind": "log", "text": "Action processed."}}


async def test_controls_registered_only_in_write_mode(api):
    tools = await api.list_tools()
    controls = {
        t.name: t for t in tools if t.name.endswith("_job") and not t.annotations.readOnlyHint
    }
    assert set(controls) == {f"{op}_job" for op in OPERATIONS}
    for name, tool in controls.items():
        assert set(tool.inputSchema["properties"]) == set(tool.inputSchema["required"]) == set(ARGS)
        assert tool.annotations.destructiveHint == (
            name in {"stop_job", "restart_job", "delete_job"}
        )


@pytest.mark.parametrize("operation", OPERATIONS + EXTRA_OPERATIONS)
async def test_only_one_specific_action_after_owner_check(api, offline, operation):
    sent, replies = offline
    replies.extend([{"jobs": [JOB]}, ACK])
    tool = f"{operation}_job" if operation in OPERATIONS else operation
    _, result = await api.call_tool(tool, ARGS)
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


@pytest.mark.parametrize("operation", OPERATIONS + EXTRA_OPERATIONS)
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


@pytest.mark.parametrize("operation", OPERATIONS + EXTRA_OPERATIONS)
async def test_cannot_override_owner_or_reuse_previous_check(api, offline, operation):
    sent, replies = offline
    replies.extend([{"jobs": [JOB]}, ACK, {"jobs": [{**JOB, "user_name": "other"}]}])
    await api.call_tool("pause_job", ARGS)
    with pytest.raises(ToolError, match="current OS user"):
        tool = f"{operation}_job" if operation in OPERATIONS else operation
        await api.call_tool(tool, ARGS)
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
        await client.control_job("append_blocks", **ARGS)
    assert not offline[0]


@pytest.mark.parametrize("reply", [None, {}, {"info": {"kind": "error", "text": "Denied"}}])
async def test_no_retry_or_false_success_after_failed_action(api, offline, reply):
    sent, replies = offline
    replies.extend([{"jobs": [JOB]}, reply])
    with pytest.raises(ToolError):
        await api.call_tool("restart_job", ARGS)
    assert len(sent) == 2 and "action" in sent[-1]
