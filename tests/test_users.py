from unittest.mock import call

import pytest
from mcp.server.fastmcp.exceptions import ToolError


@pytest.fixture
def users():
    return [
        {"id": 1, "name": "Zoe", "paused": True, "priority": 50, "jobs_num": 1},
        {
            "id": 2,
            "name": "alex",
            "host_name": "PC-02",
            "priority": 90,
            "time_register": 10,
            "time_activity": 100,
            "jobs_num": 5,
            "running_jobs_num": 1,
            "running_tasks_num": 3,
            "running_capacity_total": 300,
            "running_services": {"nuke": 3},
            "max_running_tasks": 4,
            "max_running_tasks_per_host": 2,
            "max_tasks_per_second": 1,
            "hosts_mask_exclude": "node1",
            "pools": {"/pool": 2},
            "solve_method": "solve_order",
            "solve_need": "solve_capacity",
            "errors_retries": 2,
            "errors_avoid_host": 3,
            "errors_task_same_host": 1,
            "errors_forgive_time": 300,
            "jobs_life_time": 86400,
            "custom_data": "private",
        },
        {
            "id": 3,
            "name": "alex2",
            "priority": 80,
            "time_activity": 80,
            "host_name": "PC-03",
            "jobs_num": 2,
            "running_tasks_num": 1,
            "running_capacity_total": 700,
            "running_services": {"hbatch": 1},
        },
        {"id": 4, "name": "Bob"},
    ]


@pytest.mark.parametrize(
    ("filters", "ids"),
    [
        ({"active": False}, [1, 4]),
        ({"paused": True}, [1]),
        ({"active": True, "paused": False, "name": "ALEX", "service": "nuke"}, [2]),
        ({"host_name": "pc-", "min_priority": 90}, [2]),
        ({"active_since": 100}, [2]),
        ({"has_jobs": True, "active": False}, [1]),
        ({"service": "nuk"}, []),
        ({"sort_by": "name"}, [2, 3, 4, 1]),
        ({"sort_by": "running_tasks_num", "descending": True}, [2, 3, 1, 4]),
    ],
)
async def test_user_filters(invoke, request_get, users, filters, ids):
    request_get.return_value = {"users": users}
    page = await invoke("list_users", **filters)
    assert [u["id"] for u in page["users"]] == ids
    assert page["total"] == len(ids)
    request_get.assert_awaited_once_with("users")


async def test_sort_users_before_pagination(invoke, request_get, users):
    request_get.return_value = {"users": users}
    params = dict(active=True, sort_by="running_capacity_total", descending=True, limit=1)
    first = await invoke("list_users", **params)
    assert first["total"] == 2 and first["users"][0]["id"] == 3
    second = await invoke("list_users", offset=first["next_offset"], **params)
    assert second["next_offset"] is None
    assert second["users"][0]["running_capacity_total"] == 300
    assert "private" not in str(second)


async def test_user_details_by_name_and_id(invoke, request_get, users):
    request_get.side_effect = [{"users": users}, {"users": [users[1]]}, {"users": [users[3]]}]
    detail = await invoke("get_user", user="alex")
    assert detail == await invoke("get_user", user_id=2)
    request_get.assert_awaited_with("users", ids=[2])
    assert detail["id"] == 2 and "custom_data" not in detail
    for field in (
        "host_name",
        "time_register",
        "errors_retries",
        "errors_forgive_time",
        "hosts_mask_exclude",
        "pools",
        "solve_method",
        "jobs_life_time",
        "max_running_tasks",
        "max_running_tasks_per_host",
        "max_tasks_per_second",
    ):
        assert detail[field] == users[1][field]
    idle = await invoke("get_user", user_id=4)
    assert idle["running_capacity_total"] == idle["jobs_num"] == idle["running_tasks_num"] == 0
    assert idle["running_services"] == {} and not idle["paused"]


async def test_user_log(invoke, request_get, users):
    log = {"message": {"type": "log", "list": ["first", "last"]}}
    request_get.side_effect = [{"users": users}, log, log]
    page = await invoke("get_user_log", user="alex", limit=1)
    assert page["user_id"] == 2 and page["entries"] == [{"text": "last"}]
    prior = await invoke("get_user_log", user_id=2, offset=page["next_offset"])
    assert prior["entries"] == [{"text": "first"}] and prior["next_offset"] is None
    assert request_get.await_args_list == [
        call("users"),
        call("users", ids=[2], mode="log"),
        call("users", ids=[2], mode="log"),
    ]


def order(ids, uid=2):
    return {"events": {"jobs_order": {"uids": [uid], "jids": [ids]}}}


async def test_job_order_fetches_only_current_page_and_preserves_positions(
    invoke, request_get, users
):
    request_get.side_effect = [
        {"users": users},
        order([4, 9, 8, 1, 2]),
        {
            "jobs": [
                {"id": 1, "name": "last", "state": " DON", "command": "private"},
                {"id": 9, "name": "first", "state": " RUN"},
            ]
        },
    ]
    page = await invoke("get_user_jobs_order", user="alex", offset=1, limit=3)
    assert page["user_id"] == 2 and page["total"] == 5 and page["next_offset"] == 4
    assert page["job_ids"] == [9, 8, 1]
    assert [j["position"] for j in page["jobs"]] == [2, 3, 4]
    assert [j["id"] for j in page["jobs"]] == page["job_ids"]
    assert page["jobs"][1]["unavailable"] and page["jobs"][2]["state"] == "DON"
    assert "private" not in str(page)
    assert request_get.await_args_list == [
        call("users"),
        call("users", ids=[2], mode="jobs_order"),
        call("jobs", ids=[9, 8, 1]),
    ]


@pytest.mark.parametrize(
    ("ids", "params"),
    [
        ([], {}),
        ([9], {"offset": 1}),
        ([9], {"include_details": False}),
    ],
)
async def test_skip_job_lookup(invoke, request_get, ids, params):
    request_get.return_value = order(ids)
    page = await invoke("get_user_jobs_order", user_id=2, **params)
    assert page["job_ids"] == ids[params.get("offset", 0) :]
    assert not page.get("jobs")
    request_get.assert_awaited_once_with("users", ids=[2], mode="jobs_order")


@pytest.mark.parametrize("data", [{}, order([5], uid=1), order("bad"), order([0]), order([True])])
async def test_invalid_order_never_fetches_jobs(invoke, request_get, data):
    request_get.return_value = data
    with pytest.raises(ToolError):
        await invoke("get_user_jobs_order", user_id=2)
    request_get.assert_awaited_once_with("users", ids=[2], mode="jobs_order")


@pytest.mark.parametrize(
    ("tool", "args"),
    [
        ("get_user", {}),
        ("get_user", {"user": "alex", "user_id": 2}),
        ("get_user_log", {"user_id": 0}),
        ("get_user_log", {"user": ""}),
        ("get_user_jobs_order", {"user": "alex", "user_id": 2}),
        ("list_users", {"sort_by": "invalid"}),
        ("list_users", {"active_since": -1}),
    ],
)
async def test_invalid_params(invoke, request_get, tool, args):
    with pytest.raises(ToolError):
        await invoke(tool, **args)
    request_get.assert_not_awaited()


async def test_user_lookup_is_exact(invoke, request_get, users):
    request_get.return_value = {"users": users}
    with pytest.raises(ToolError, match="not found"):
        await invoke("get_user_log", user="ALEX")
    request_get.assert_awaited_once_with("users")


async def test_user_shares_use_different_denominators(invoke, request_get, users):
    jobs = [
        {
            "user_name": "alex",
            "state": " RUN",
            "running_tasks_num": 3,
            "running_capacity_total": 300,
        },
        {"user_name": "alex", "state": " ERR OFF", "tasks_error": 1},
        {
            "user_name": "alex2",
            "state": " RUN",
            "running_tasks_num": 1,
            "running_capacity_total": 700,
        },
        {"user_name": "Zoe", "state": " DON"},
    ]
    request_get.side_effect = [{"jobs": jobs}, {"renders": []}, {"branches": []}, {"users": users}]
    stats = (await invoke("get_farm_status"))["users"]
    assert stats["total"] == 4 and stats["with_jobs"] == 3 and stats["running"] == 2
    assert stats["paused"] == stats["with_errors"] == 1
    assert stats["running_capacity_total"] == 1000
    alex = stats["by_user"]["alex"]
    assert alex["jobs"]["total"] == 2 and alex["tasks"]["error"] == 1
    assert alex["task_share_pct"] == 75 and alex["capacity_share_pct"] == 30


async def test_idle_farm_has_zero_shares(invoke, request_get):
    request_get.side_effect = [
        {"jobs": [{"user_name": "alex", "state": " DON"}]},
        {"renders": []},
        {"branches": []},
        {"users": [{"name": "alex"}]},
    ]
    stats = (await invoke("get_farm_status"))["users"]
    assert stats["running"] == 0
    alex = stats["by_user"]["alex"]
    assert alex["task_share_pct"] == alex["capacity_share_pct"] == 0
