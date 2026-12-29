import pytest
from mcp.server.fastmcp.exceptions import ToolError

from afanasy_mcp.client import AfanasyClient, AfanasyError, Settings

TARGET = {"render_id": 7, "name": "node-07"}
NODE = {"id": 7, "name": "node-07", "user_name": "other", "state": " ONL NBY PAU"}
GET = {"get": {"type": "renders", "ids": [7]}}
ACK = {"info": {"kind": "log", "text": "Action processed."}}


async def test_render_tools_registered_in_write_mode(api):
    tools = await api.list_tools()
    assert len(tools) == 43
    controls = {
        t.name: t
        for t in tools
        if "render_id" in t.inputSchema["properties"] and not t.annotations.readOnlyHint
    }
    assert set(controls) == {
        "set_render_mode",
        "set_render_user",
        "pause_render",
        "unpause_render",
        "heal_render",
        "eject_tasks",
        "eject_tasks_keep_my",
    }
    for tool in controls.values():
        assert set(TARGET) <= set(tool.inputSchema["required"])


@pytest.mark.parametrize(
    "change",
    [
        {"mode": "free"},
        {"user": "alex"},
        {"paused": True},
        {"paused": False},
        {"mode": "nimby", "user": "alex"},
        {"operation": "heal_sick"},
        {"operation": "eject_tasks"},
        {"operation": "eject_tasks_keep_my"},
    ],
)
async def test_read_only_blocks_render_changes(offline, change):
    with pytest.raises(AfanasyError, match="AFANASY_READ_ONLY"):
        await AfanasyClient(Settings()).control_render(**TARGET, **change)
    assert not offline[0]


@pytest.mark.parametrize(
    ("tool", "args", "params", "after"),
    [
        ("set_render_mode", {"mode": "free"}, {"nimby": False}, {"state": " ONL PAU"}),
        ("set_render_mode", {"mode": "nimby"}, {"nimby": True}, {"state": " ONL NbY PAU"}),
        ("set_render_mode", {"mode": "NIMBY"}, {"NIMBY": True}, {"state": " ONL NBY PAU"}),
        ("set_render_user", {"user": "alex"}, {"user_name": "alex"}, {"user_name": "alex"}),
        (
            "set_render_mode",
            {"mode": "nimby", "user": "alex"},
            {"nimby": True, "user_name": "alex"},
            {"state": " ONL NbY PAU", "user_name": "alex"},
        ),
        ("pause_render", {}, {"paused": True}, {"state": " ONL NBY PAU"}),
        ("unpause_render", {}, {"paused": False}, {"state": " ONL NBY"}),
    ],
)
async def test_one_action_for_any_owner_and_readback(api, offline, tool, args, params, after):
    sent, replies = offline
    updated = {**NODE, **after}
    replies.extend([{"renders": [NODE]}, ACK, {"renders": [updated]}])
    _, result = await api.call_tool(tool, {**TARGET, **args})
    assert sent == [
        GET,
        {
            "action": {
                "type": "renders",
                "ids": [7],
                "user_name": "artist",
                "host_name": "test-pc",
                "params": params,
            }
        },
        GET,
    ]
    assert result["acknowledged"] and result["verified"]
    assert result["user_name"] == updated["user_name"]
    assert result["paused"] == ("PAU" in updated["state"])
    assert result["mode"] == args.get("mode", "NIMBY")


@pytest.mark.parametrize(
    "renders",
    [
        [],
        [NODE, NODE],
        [{**NODE, "name": "node-070"}],
        [{**NODE, "id": 1}],
        [{**NODE, "state": ""}],
        [{**NODE, "locked": True}],
    ],
)
async def test_target_check_prevents_changes(api, offline, renders):
    sent, replies = offline
    replies.append({"renders": renders})
    with pytest.raises(ToolError):
        await api.call_tool("pause_render", TARGET)
    assert sent == [GET]


@pytest.mark.parametrize(
    "args",
    [
        {"mode": "Nimby"},
        {"mode": "free", "user": "alex"},
        {"mode": "NIMBY", "user": "alex"},
        {"mode": "nimby", "user": " "},
        {"mode": "nimby", "user": 'a"b'},
        {"mode": "nimby", "user": "a\\b"},
        {"mode": "nimby", "user": "a\nb"},
        {"mode": "free", "render_id": 0},
        {"mode": "free", "render_id": True},
        {"mode": "free", "name": ""},
    ],
)
async def test_invalid_args_never_reach_farm(api, offline, args):
    with pytest.raises(ToolError):
        await api.call_tool("set_render_mode", {**TARGET, **args})
    assert not offline[0]


@pytest.mark.parametrize("reply", [None, {"info": {"kind": "error", "text": "Denied"}}, {}])
async def test_render_action_errors_are_not_retried(api, offline, reply):
    sent, replies = offline
    replies.extend([{"renders": [NODE]}, reply])
    with pytest.raises(ToolError):
        await api.call_tool("unpause_render", TARGET)
    assert len(sent) == 2 and "action" in sent[-1]


@pytest.mark.parametrize(
    "readback",
    [
        None,
        {"renders": []},
        {"renders": [{**NODE, "state": None}]},
        {"renders": [NODE]},
        {"renders": [{**NODE, "state": " ONL NbY"}]},
        {"renders": [{**NODE, "user_name": "alex"}]},
    ],
)
async def test_acknowledgement_is_distinct_from_verification(api, offline, readback):
    sent, replies = offline
    replies.extend([{"renders": [NODE]}, ACK, readback])
    _, result = await api.call_tool("set_render_mode", {**TARGET, "mode": "nimby", "user": "alex"})
    assert result["acknowledged"] and not result["verified"]
    assert len(sent) == 3 and sent[-1] == GET


async def test_list_renders_by_user_and_mode(invoke, request_get):
    request_get.return_value = {
        "renders": [
            NODE,
            {**NODE, "id": 8, "state": " ONL NbY"},
            {**NODE, "id": 9, "state": " ONL PAU"},
            {**NODE, "id": 10, "user_name": "other2"},
        ]
    }
    for mode, expected in (("NIMBY", 7), ("nimby", 8), ("free", 9)):
        page = await invoke("list_renders", user="other", mode=mode)
        assert page["total"] == 1
        node = page["renders"][0]
        assert node["id"] == expected and node["mode"] == mode
        assert node["paused"] == (expected != 8)


@pytest.mark.parametrize(
    ("tool", "operation", "after", "verified"),
    [
        ("heal_render", "heal_sick", {"state": "ONL RUN"}, True),
        ("heal_render", "heal_sick", {"state": "ONL SIC"}, False),
        ("eject_tasks", "eject_tasks", {"state": "ONL"}, True),
        ("eject_tasks", "eject_tasks", {"state": "ONL RUN"}, False),
        (
            "eject_tasks_keep_my",
            "eject_tasks_keep_my",
            {"state": "ONL RUN", "tasks": [{"user_name": "artist"}]},
            True,
        ),
        (
            "eject_tasks_keep_my",
            "eject_tasks_keep_my",
            {"state": "ONL RUN", "tasks": [{"user_name": "other"}]},
            False,
        ),
    ],
)
async def test_render_operation_and_verification(api, offline, tool, operation, after, verified):
    sent, replies = offline
    before = {**NODE, "state": "ONL RUN SIC", "tasks": [{"user_name": "other"}]}
    replies.extend([{"renders": [before]}, ACK, {"renders": [{**NODE, **after}]}])
    _, result = await api.call_tool(tool, TARGET)
    assert result["acknowledged"] and result["verified"] is verified
    assert sent == [
        GET,
        {
            "action": {
                "type": "renders",
                "ids": [7],
                "user_name": "artist",
                "host_name": "test-pc",
                "operation": {"type": operation},
            }
        },
        GET,
    ]
    if tool == "eject_tasks_keep_my":
        assert result["kept_user"] == "artist"


@pytest.mark.parametrize("tool", ["heal_render", "eject_tasks", "eject_tasks_keep_my"])
async def test_locked_render_rejects_operations(api, offline, tool):
    sent, replies = offline
    replies.append({"renders": [{**NODE, "locked": True}]})
    with pytest.raises(ToolError, match="locked"):
        await api.call_tool(tool, TARGET)
    assert sent == [GET]


@pytest.mark.parametrize(
    "change", [{"operation": "reboot"}, {"operation": "eject_tasks", "paused": True}]
)
async def test_unsupported_render_operations(offline, change):
    with pytest.raises(AfanasyError, match="operation"):
        await AfanasyClient(Settings(read_only=False)).control_render(**TARGET, **change)
    assert not offline[0]
