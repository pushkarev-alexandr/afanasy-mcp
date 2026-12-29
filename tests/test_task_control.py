import pytest
from mcp.server.fastmcp.exceptions import ToolError

from afanasy_mcp.client import AfanasyClient, AfanasyError, Settings

JOB = {
    "id": 8,
    "serial": 172,
    "user_name": "artist",
    "blocks": [{"block_num": 0, "tasks_num": 1}, {"block_num": 1, "tasks_num": 4}],
}
ARGS = {"job_id": 8, "serial": 172, "block_id": 1, "task_ids": [3, 0]}
GET = {"get": {"type": "jobs", "ids": [8]}}
ACK = {"info": {"kind": "info", "text": "Action processed."}}
TOOLS = {
    "restart_tasks": "restart",
    "skip_tasks": "skip",
    "suspend_tasks": "suspend",
    "continue_tasks": "continue",
    "mark_tasks_done": "done",
    "try_tasks_next": "trynext",
}


@pytest.mark.parametrize(("tool", "op"), TOOLS.items())
async def test_selected_task_action(api, offline, tool, op):
    sent, replies = offline
    replies.extend([{"jobs": [JOB]}, ACK])
    _, result = await api.call_tool(tool, ARGS)
    operation = {"type": op, "task_ids": [3, 0]}
    if op == "trynext":
        operation["mode"] = "append"
    assert sent == [
        GET,
        {
            "action": {
                "type": "jobs",
                "ids": [8],
                "block_ids": [1],
                "user_name": "artist",
                "host_name": "test-pc",
                "operation": operation,
            }
        },
    ]
    assert result["acknowledged"] and result["operation"] == op
    assert result.items() >= ARGS.items()


@pytest.mark.parametrize("operation", TOOLS.values())
async def test_read_only_blocks_tasks(offline, operation):
    with pytest.raises(AfanasyError, match="AFANASY_READ_ONLY"):
        await AfanasyClient(Settings()).control_tasks(operation, **ARGS)
    assert not offline[0]


@pytest.mark.parametrize(
    "args",
    [
        {"task_ids": []},
        {"task_ids": None},
        {"task_ids": [False]},
        {"task_ids": [1, 1]},
        {"task_ids": [-1]},
        {"task_ids": [2**31]},
        {"task_ids": ["0"]},
        {"block_id": -1},
        {"block_id": True},
        {"job_id": 1},
    ],
)
async def test_invalid_selection_rejected_locally(api, offline, args):
    with pytest.raises(ToolError):
        await api.call_tool("restart_tasks", {**ARGS, **args})
    assert not offline[0]


@pytest.mark.parametrize(
    "update",
    [
        {"user_name": "other"},
        {"serial": 173},
        {"locked": True},
        {"blocks": []},
        {"blocks": [{}, {"block_num": 0, "tasks_num": 4}]},
        {"blocks": [{}, {}]},
        {"blocks": [{}, {"tasks_num": 3}]},
    ],
)
async def test_no_partial_task_actions(api, offline, update):
    sent, replies = offline
    replies.append({"jobs": [{**JOB, **update}]})
    with pytest.raises(ToolError):
        await api.call_tool("mark_tasks_done", {**ARGS, "task_ids": [0, 3]})
    assert sent == [GET]


async def test_block_reset_scope(api, offline):
    sent, replies = offline
    replies.extend([{"jobs": [JOB]}, ACK, {"jobs": [JOB]}])
    args = {"job_id": 8, "serial": 172, "block_id": 0}
    _, result = await api.call_tool("reset_error_hosts", args)
    assert result["block_id"] == 0
    assert sent[1]["action"]["block_ids"] == [0]
    assert sent[1]["action"]["operation"] == {"type": "reset_error_hosts"}
    with pytest.raises(ToolError, match="block index"):
        await api.call_tool("reset_error_hosts", {**args, "block_id": 2})
    assert sent[2:] == [GET]


async def test_job_report_keeps_scope_when_paging(invoke, request_get):
    request_get.return_value = {
        "message": {
            "type": "error_hosts",
            "list": [
                "Block['empty'] error hosts:",
                "Block['beauty'] error hosts:",
                "node-07: 3 at 12:00 - ! AVOIDING !",
                "Task[0] error hosts: ",
                "node-07: 1 at 12:00",
                "Block['other'] error hosts:",
                "unknown format",
            ],
        }
    }
    data = await invoke("get_error_hosts", job_id=8, limit=1)
    request_get.assert_awaited_once_with("jobs", ids=[8], mode="error_hosts")
    assert data["total"] == 3 and data["next_offset"] == 1
    assert data["error_hosts"] == [
        {
            "block_id": 1,
            "block_name": "beauty",
            "task_id": None,
            "host": "node-07",
            "errors": 3,
            "avoiding": True,
            "last_error_text": "12:00",
        }
    ]
    task, unknown = (await invoke("get_error_hosts", job_id=8, offset=1))["error_hosts"]
    assert task["task_id"] == 0 and not task["avoiding"] and task["errors"] == 1
    assert unknown["task_id"] is None and unknown["text"] == "unknown format"


async def test_task_error_hosts(invoke, request_get):
    args = {"job_id": 8, "block_id": 1, "task_id": 0}
    request_get.return_value = {
        "task": {
            "type": "TErrorHosts",
            "data": "Task[0] error hosts: \nnode-07: 1 at 12:00\n"
            "node-08: 2 at 12:01 - ! AVOIDING !",
        }
    }
    data = await invoke("get_error_hosts", **args)
    request_get.assert_awaited_once_with(
        "jobs", ids=[8], mode="error_hosts", block_ids=[1], task_ids=[0]
    )
    assert data["total"] == 2
    assert data["error_hosts"][1]["avoiding"] and data["error_hosts"][1]["block_id"] == 1
    request_get.return_value = {"task": {"type": "TErrorHosts", "data": ""}}
    assert (await invoke("get_error_hosts", **args))["error_hosts"] == []


@pytest.mark.parametrize("args", [{"block_id": 0}, {"task_id": 0}])
async def test_incomplete_task_selection(invoke, request_get, args):
    with pytest.raises(ToolError, match="both"):
        await invoke("get_error_hosts", job_id=8, **args)
    request_get.assert_not_awaited()


@pytest.mark.parametrize(
    ("args", "data"),
    [
        ({}, {"message": {"type": "log", "list": ["unrelated"]}}),
        ({}, {"message": {"type": "error_hosts", "list": [None]}}),
        ({"block_id": 0, "task_id": 0}, {"task": {"type": "TOutput", "data": "unrelated"}}),
    ],
)
async def test_invalid_error_host_response(invoke, request_get, args, data):
    request_get.return_value = data
    with pytest.raises(ToolError, match="error host report"):
        await invoke("get_error_hosts", job_id=8, **args)
