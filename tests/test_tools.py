from unittest.mock import AsyncMock, call

import pytest
from mcp.server.fastmcp.exceptions import ToolError

from afanasy_mcp.client import AfanasyClient, Settings
from afanasy_mcp.server import create_server


@pytest.fixture
def request_get(monkeypatch):
    for name in ("HOST", "PORT", "TIMEOUT", "READ_ONLY"):
        monkeypatch.delenv(f"AFANASY_{name}", raising=False)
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
def job():
    return {
        "id": 8,
        "name": "Shot 01",
        "state": " RDY RUN",
        "user_name": "artist",
        "running_tasks_num": 1,
        "tasks_ready": 1,
        "time_creation": 123,
        "blocks": [
            {
                "name": "beauty",
                "block_num": 0,
                "flags": 1,
                "frame_first": 101,
                "frame_last": 108,
                "frames_per_task": 3,
                "frames_inc": 2,
                "tasks_num": 2,
                "service": "nuke",
                "command": "private",
                "environment": {"KEY": "private"},
            },
            {"name": "other", "block_num": 1, "tasks_num": 1, "flags": 0},
        ],
    }


@pytest.mark.parametrize("read_only", [True, False])
async def test_only_read_tools_registered(request_get, read_only):
    api = create_server(AfanasyClient(Settings(read_only=read_only)))
    tools = await api.list_tools()
    assert {t.name for t in tools} == {
        "get_farm_status",
        "list_branches",
        "get_branch",
        "get_branch_log",
        "list_jobs",
        "get_job",
        "get_job_progress",
        "get_job_log",
        "get_task_output",
        "list_renders",
        "get_render_resources",
        "list_pools",
        "list_users",
    }
    assert all(t.annotations.readOnlyHint and not t.annotations.destructiveHint for t in tools)
    request_get.assert_not_awaited()


async def test_status_counts_overlapping_flags(invoke, request_get, job):
    request_get.side_effect = [
        {"jobs": [job, {"state": " ERR OFF", "tasks_error": 3}, {}]},
        {"renders": [{"state": " ONL NBY"}, {"state": " ONL RUN"}, {"state": " OFF"}]},
        {"branches": []},
    ]
    status = await invoke("get_farm_status")
    assert status["jobs"]["total"] == 3
    assert status["jobs"]["by_state"] == {"RUN": 1, "RDY": 1, "ERR": 1, "OFF": 1, "UNKNOWN": 1}
    assert status["renders"]["by_state"]["ONL"] == 2
    assert status["online_idle"] == 1
    assert status["tasks"] == {"running": 1, "ready": 1, "error": 3}
    assert status["branches"]["total"] == 0
    assert status["branches"]["by_branch"] == {}


@pytest.fixture
def branches():
    return [
        {"id": 4, "name": "/Show/FX/Fire", "parent": "/Show/FX", "paused": True},
        {"id": 1, "name": "/", "parent": "", "branches_total": 4, "jobs_total": 2},
        {
            "id": 2,
            "name": "/Show",
            "parent": "/",
            "priority": 90,
            "jobs_total": 2,
            "jobs_running": 1,
            "branches_total": 2,
            "running_tasks_num": 1,
            "running_capacity_total": 500,
            "max_running_tasks": 6,
            "max_tasks_per_second": 2,
            "solve_method": "solve_priority",
            "solve_need": "solve_capacity",
            "create_childs": True,
            "active_users": [{"id": 7, "name": "artist", "running_tasks_num": 1}],
            "active_jobs": [{"id": 8, "name": "Shot", "user_name": "artist", "state": " RUN"}],
            "custom_data": "private",
        },
        {"id": 3, "name": "/Show/FX", "parent": "/Show", "jobs_total": 1, "jobs_error": 1},
        {"id": 5, "name": "/show", "parent": "/"},
    ]


async def test_farm_status_counts_jobs_once_per_direct_branch(invoke, request_get, branches, job):
    request_get.side_effect = [
        {
            "jobs": [
                {**job, "branch": "/Show", "running_capacity_total": 500},
                {"branch": "/Show/FX", "state": " ERR OFF", "tasks_error": 1},
            ]
        },
        {"renders": []},
        {"branches": branches},
    ]
    status = await invoke("get_farm_status")
    stats = status["branches"]
    assert stats["total"] == 5
    assert stats["paused"] == stats["running"] == stats["with_errors"] == 1
    groups = stats["by_branch"]
    assert set(groups) == {"/Show", "/Show/FX"}
    assert groups["/Show"]["jobs"]["total"] == 1
    assert groups["/Show"]["running_capacity_total"] == 500
    assert groups["/Show/FX"]["tasks"]["error"] == 1
    for key, count in status["tasks"].items():
        assert sum(group["tasks"][key] for group in groups.values()) == count


async def test_list_branches_filters_and_pagination(invoke, request_get, branches):
    request_get.return_value = {"branches": branches}
    filters = dict(parent="/", name="SHOW", paused=False, limit=1)
    page = await invoke("list_branches", **filters)
    request_get.assert_awaited_once_with("branches")
    assert page["total"] == 2 and page["branches"][0]["name"] == "/Show"
    assert "active_jobs" not in page["branches"][0]
    page = await invoke("list_branches", offset=page["next_offset"], **filters)
    assert page["next_offset"] is None
    empty = page["branches"][0]
    assert empty["name"] == "/show" and empty["jobs_total"] == 0
    assert not empty["paused"]
    paused = await invoke("list_branches", paused=True)
    assert [b["id"] for b in paused["branches"]] == [4]


@pytest.mark.parametrize("selector", [{"branch": "/Show"}, {"branch_id": 2}])
async def test_branch_details(invoke, request_get, branches, selector):
    request_get.return_value = {"branches": branches}
    detail = await invoke("get_branch", **selector)
    request_get.assert_awaited_once_with("branches")
    assert detail["parent"] == "/" and detail["branches_total"] == 2
    assert detail["children"] == [{"id": 3, "name": "/Show/FX"}]
    assert detail["priority"] == 90 and detail["max_running_tasks"] == 6
    assert detail["solve_method"] == "solve_priority" and detail["create_childs"]
    assert detail["solve_jobs"] is False
    assert detail["running_capacity_total"] == 500
    assert detail["active_users"][0]["name"] == "artist"
    assert detail["active_jobs"][0]["id"] == 8
    assert "private" not in str(detail)


async def test_branch_log_by_path_and_id(invoke, request_get, branches):
    log = {"message": {"type": "log", "name": "/show", "list": ["old", "new"]}}
    request_get.side_effect = [{"branches": branches}, log, log]
    page = await invoke("get_branch_log", branch="/show", limit=1)
    assert page["branch_id"] == 5 and page["entries"] == [{"text": "new"}]
    prior = await invoke("get_branch_log", branch_id=5, offset=page["next_offset"])
    assert prior["entries"] == [{"text": "old"}] and prior["next_offset"] is None
    assert request_get.await_args_list == [
        call("branches"),
        call("branches", ids=[5], mode="log"),
        call("branches", ids=[5], mode="log"),
    ]


async def test_unknown_branch_and_invalid_log(invoke, request_get, branches):
    request_get.return_value = {"branches": branches}
    with pytest.raises(ToolError, match="not found"):
        await invoke("get_branch", branch_id=100)
    with pytest.raises(ToolError, match="not found"):
        await invoke("get_branch_log", branch="/SHOW")
    with pytest.raises(ToolError, match="Missing log"):
        await invoke("get_branch_log", branch_id=1)


async def test_job_branch_filter_respects_path_boundaries(invoke, request_get, job):
    paths = ["/", "/Show", "/Show/FX/Fire", "/Show2", "/show"]
    request_get.return_value = {
        "jobs": [{**job, "id": i, "branch": path} for i, path in enumerate(paths, 1)]
    }
    direct = await invoke("list_jobs", branch="/Show")
    assert [j["branch"] for j in direct["jobs"]] == ["/Show"]
    tree = await invoke("list_jobs", branch="/Show", include_descendants=True, state="RUN")
    assert [j["branch"] for j in tree["jobs"]] == ["/Show/FX/Fire", "/Show"]
    root = await invoke("list_jobs", branch="/", include_descendants=True)
    assert root["total"] == len(paths)
    request_get.assert_awaited_with("jobs")


async def test_job_filters_pagination_and_details(invoke, request_get, job):
    request_get.return_value = {
        "jobs": [
            job,
            {**job, "id": 9},
            {**job, "id": 10, "user_name": "other"},
            {**job, "id": 11, "state": " DON"},
        ]
    }
    filters = dict(user="artist", name="shot", service="nuke", state="RUN", limit=1)
    page = await invoke("list_jobs", **filters)
    assert page["total"] == 2 and page["jobs"][0]["id"] == 9
    page = await invoke("list_jobs", offset=page["next_offset"], **filters)
    assert page["next_offset"] is None and page["jobs"][0]["id"] == 8
    request_get.return_value = {"jobs": [job]}
    details = await invoke("get_job", job_id=8)
    request_get.assert_awaited_with("jobs", ids=[8], mode="full")
    assert "private" not in str(details)
    assert details["blocks"][0]["frame_first"] == 101
    assert details["tasks_total"] == 3


async def test_progress_preserves_indices_and_frame_step(invoke, request_get, job):
    progress = {
        "job_progress": {
            "id": 8,
            "progress": [
                [{"state": " RUN", "per": 50}, {"state": " ERR", "err": 2, "hst": "node"}],
                [{"state": " ERR"}],
            ],
        }
    }
    request_get.side_effect = [{"jobs": [job]}, progress] * 2
    page = await invoke("get_job_progress", job_id=8, state="ERR")
    assert request_get.await_args_list == [
        call("jobs", ids=[8]),
        call("jobs", ids=[8], mode="progress"),
    ]
    assert page["total"] == 2 and page["blocks"][0]["total"] == 2
    assert page["tasks"][0] == {
        "block_id": 0,
        "task_id": 1,
        "state": "ERR",
        "errors": 2,
        "host": "node",
        "frame_first": 107,
        "frame_last": 107,
        "frames_inc": 2,
    }
    assert "frame_first" not in page["tasks"][1]
    result = await invoke("get_job_progress", job_id=8, block_id=0, limit=1)
    assert result["total"] == 2
    assert result["tasks"][0]["frame_last"] == 105
    assert result["tasks"][0]["percent"] == 50


async def test_log_and_saved_output(invoke, request_get):
    request_get.return_value = {"message": {"type": "log", "list": ["old", "new"]}}
    log = await invoke("get_job_log", job_id=8, limit=1)
    request_get.assert_awaited_with("jobs", ids=[8], mode="log")
    assert log["entries"] == [{"text": "new"}]
    request_get.return_value = {"task": {"data": "ERROR: render\ntail…"}}
    args = dict(job_id=8, block_id=0, task_id=1, number=2, max_chars=5)
    result = await invoke("get_task_output", **args)
    assert result["output"] == "tail…"
    request_get.assert_awaited_with(
        "jobs",
        ids=[8],
        mode="output",
        block_ids=[0],
        task_ids=[1],
        number=2,
    )
    prior = await invoke("get_task_output", offset=result["next_offset"], **args)
    assert prior["output"] == "nder\n"


@pytest.mark.parametrize(
    "task",
    [
        {"data": "ERROR: Task is not started."},
        {"data": "ERROR: Can't get ouput of a running task.", "render_id": 3},
        {"data": "ERROR: Invalid block and task numbers"},
        {},
    ],
)
async def test_output_errors(invoke, request_get, task):
    request_get.return_value = {"task": task}
    with pytest.raises(ToolError):
        await invoke("get_task_output", job_id=8, block_id=0, task_id=1)


async def test_renders_and_resources(invoke, request_get):
    request_get.return_value = {
        "renders": [
            {"name": "Node1", "state": " ONL NbY", "pool": "/farm", "id": 1},
            {"name": "Node2", "state": " ONL NBY", "pool": "/farm", "id": 2},
        ]
    }
    result = await invoke("list_renders", name="node", pool="/farm", state="NbY")
    assert [r["id"] for r in result["renders"]] == [1]
    request_get.return_value = {
        "renders": [
            {"id": 1, "host_name": "Node1", "host_resources": {"gpu_gpu_util": 40}},
        ]
    }
    result = await invoke("get_render_resources", render_id=1)
    request_get.assert_awaited_with("renders", ids=[1], mode="resources")
    assert result["renders"][0]["host_resources"]["gpu_gpu_util"] == 40
    request_get.return_value = {"renders": [{"host_name": "offline", "id": 3}]}
    result = await invoke("get_render_resources")
    assert result["renders"][0]["host_resources"] is None


@pytest.mark.parametrize("collection", ["pools", "users"])
async def test_name_filters(invoke, request_get, collection):
    request_get.return_value = {collection: [{"name": "one"}, {"name": "two"}]}
    page = await invoke(f"list_{collection}", name="ON")
    request_get.assert_awaited_with(collection)
    assert page[collection] == [{"name": "one"}]


@pytest.mark.parametrize(
    ("name", "arguments"),
    [
        ("list_jobs", {"limit": 101}),
        ("list_jobs", {"include_descendants": True}),
        ("list_jobs", {"branch": "relative"}),
        ("list_branches", {"parent": "//"}),
        ("get_branch", {}),
        ("get_branch", {"branch_id": 0}),
        ("get_branch", {"branch_id": 2, "branch": "/Show"}),
        ("get_branch_log", {}),
        ("get_branch_log", {"branch_id": 2, "branch": "/Show"}),
        ("list_users", {"offset": -1}),
        ("get_job", {"job_id": 0}),
        ("get_job", {"job_id": 2**31}),
        ("get_task_output", {"job_id": 1, "block_id": -1, "task_id": 0}),
    ],
)
async def test_invalid_args_never_reach_farm(invoke, request_get, name, arguments):
    with pytest.raises(ToolError):
        await invoke(name, **arguments)
    request_get.assert_not_awaited()
