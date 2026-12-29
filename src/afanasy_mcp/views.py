"""Compact monitoring data for MCP. Keep commands and job environments out of results."""

import re
from collections import Counter, defaultdict
from collections.abc import Iterable

from .client import AfanasyError, Record, render_mode


def select(row: Record, fields: str) -> Record:
    return {key: row[key] for key in fields.split() if key in row}


def matches_name(value: str, name: str | None) -> bool:
    return name is None or name.casefold() in value.casefold()


def matches_state(row: Record, state: str | None) -> bool:
    # Render flags NbY and NBY have distinct meanings.
    return state is None or state in row.get("state", "").split()


def page(key: str, rows: Iterable[Record | int], offset: int, limit: int) -> Record:
    items = []
    total = 0
    for row in rows:
        if offset <= total < offset + limit:
            items.append(row)
        total += 1
    end = offset + len(items)
    return {
        key: items,
        "total": total,
        "offset": offset,
        "next_offset": end if end < total else None,
    }


def state_counts(rows: list[Record]) -> Record:
    flags = Counter()
    for row in rows:
        flags.update(row.get("state", "").split() or ["UNKNOWN"])
    return {"total": len(rows), "by_state": dict(flags)}


def task_counts(jobs: list[Record]) -> Record:
    return {
        "running": sum(j.get("running_tasks_num", 0) for j in jobs),
        "ready": sum(j.get("tasks_ready", 0) for j in jobs),
        "error": sum(j.get("tasks_error", 0) for j in jobs),
    }


def workload_by(jobs: list[Record], field: str) -> dict[str, Record]:
    # Use one jobs snapshot for all breakdowns. Branch counters include descendants
    # and would count jobs twice if summed across the hierarchy.
    groups = defaultdict(list)
    for job in jobs:
        if job.get(field):
            groups[job[field]].append(job)

    return {
        key: {
            "jobs": state_counts(group),
            "tasks": task_counts(group),
            "running_capacity_total": sum(j.get("running_capacity_total", 0) for j in group),
        }
        for key, group in sorted(groups.items())
    }


def branch_stats(branches: list[Record], jobs: list[Record]) -> Record:
    by_branch = workload_by(jobs, "branch")
    return {
        "total": len(branches),
        "paused": sum(bool(b.get("paused")) for b in branches),
        "running": sum("RUN" in stats["jobs"]["by_state"] for stats in by_branch.values()),
        "with_errors": sum("ERR" in stats["jobs"]["by_state"] for stats in by_branch.values()),
        "by_branch": by_branch,
    }


def user_stats(users: list[Record], jobs: list[Record]) -> Record:
    by_user = workload_by(jobs, "user_name")
    tasks = sum(j.get("running_tasks_num", 0) for j in jobs)
    capacity = sum(j.get("running_capacity_total", 0) for j in jobs)
    for stats in by_user.values():
        stats["task_share_pct"] = round(100 * stats["tasks"]["running"] / tasks, 2) if tasks else 0
        stats["capacity_share_pct"] = (
            round(100 * stats["running_capacity_total"] / capacity, 2) if capacity else 0
        )
    return {
        "total": len(users),
        "paused": sum(bool(u.get("paused")) for u in users),
        "with_jobs": len(by_user),
        "running": sum(stats["tasks"]["running"] > 0 for stats in by_user.values()),
        "with_errors": sum("ERR" in stats["jobs"]["by_state"] for stats in by_user.values()),
        "running_capacity_total": capacity,
        "by_user": by_user,
    }


def farm_status(
    jobs: list[Record], renders: list[Record], branches: list[Record], users: list[Record]
) -> Record:
    return {
        "jobs": state_counts(jobs),
        "renders": state_counts(renders),
        "online_idle": sum(
            matches_state(r, "ONL") and not matches_state(r, "RUN") for r in renders
        ),
        "tasks": task_counts(jobs),
        "branches": branch_stats(branches, jobs),
        "users": user_stats(users, jobs),
    }


def user_summary(user: Record) -> Record:
    return {
        **select(
            user,
            "id name priority host_name max_running_tasks max_running_tasks_per_host "
            "time_register time_activity",
        ),
        "paused": user.get("paused", False),
        "jobs_num": user.get("jobs_num", 0),
        "running_jobs_num": user.get("running_jobs_num", 0),
        "running_tasks_num": user.get("running_tasks_num", 0),
        "running_capacity_total": user.get("running_capacity_total", 0),
        "running_services": user.get("running_services", {}),
    }


def user_details(user: Record) -> Record:
    return {
        **user_summary(user),
        **select(
            user,
            "annotation locked hidden max_tasks_per_second hosts_mask hosts_mask_exclude "
            "hosts_mask_type need_os need_properties need_power need_memory need_hdd pools "
            "solve_method solve_need errors_retries errors_avoid_host errors_task_same_host "
            "errors_forgive_time jobs_life_time",
        ),
    }


def branch_summary(branch: Record) -> Record:
    # CGRU omits zero counters and false flags from JSON.
    counters = (
        "branches_total",
        "jobs_total",
        "jobs_running",
        "jobs_done",
        "jobs_ready",
        "jobs_error",
        "tasks_ready",
        "tasks_error",
        "running_tasks_num",
        "running_capacity_total",
    )
    return {
        **select(branch, "id name parent priority max_running_tasks max_running_tasks_per_host"),
        "paused": branch.get("paused", False),
        **{key: branch.get(key, 0) for key in counters},
    }


def branch_details(branch: Record, branches: list[Record]) -> Record:
    children = [select(b, "id name") for b in branches if b.get("parent") == branch["name"]]
    return {
        **branch_summary(branch),
        **select(
            branch,
            "annotation time_creation time_empty solve_method solve_need max_tasks_per_second "
            "hosts_mask hosts_mask_exclude hosts_mask_type need_os need_properties need_power "
            "need_memory need_hdd pools running_services locked hidden",
        ),
        "create_childs": branch.get("create_childs", False),
        "solve_jobs": branch.get("solve_jobs", False),
        "children": sorted(children, key=lambda b: b["name"]),
        "active_jobs": [
            select(j, "id name user_name state running_tasks_num running_capacity_total")
            for j in branch.get("active_jobs", [])
        ],
        "active_users": [
            select(u, "id name running_tasks_num running_capacity_total")
            for u in branch.get("active_users", [])
        ],
    }


def log_entries(data: Record, offset: int, limit: int) -> Record:
    message = data.get("message")
    if not isinstance(message, dict) or not isinstance(message.get("list"), list):
        raise AfanasyError("Missing log in Afanasy response")
    lines = ({"text": line} for line in reversed(message["list"]))
    return page("entries", lines, offset, limit)


def error_hosts(
    data: Record, job_id: int, block_id: int | None, task_id: int | None, offset: int, limit: int
) -> Record:
    # CGRU sends a list of report lines for jobs and newline-separated text for tasks.
    block_name = None
    if task_id is None:
        message = data.get("message")
        if not isinstance(message, dict) or message.get("type") != "error_hosts":
            raise AfanasyError("Expected a job error host report")
        lines = message.get("list")
        if not isinstance(lines, list) or not all(isinstance(line, str) for line in lines):
            raise AfanasyError("Missing job error host report")
    else:
        task = data.get("task")
        if (
            not isinstance(task, dict)
            or task.get("type") != "TErrorHosts"
            or not isinstance(task.get("data"), str)
        ):
            raise AfanasyError("Missing task error host report")
        block_name = task.get("block_name")
        lines = task["data"].splitlines()
    rows = _error_host_rows(lines, block_id, block_name, task_id)
    return {
        "job_id": job_id,
        "block_id": block_id,
        "task_id": task_id,
        **page("error_hosts", rows, offset, limit),
    }


def _error_host_rows(
    lines: list[str], block_id: int | None, block_name: str | None, task_id: int | None
) -> Iterable[Record]:
    # Block::v_getErrorHostsList emits one header for every block, even empty ones.
    for line in lines:
        line = line.strip()
        if not line:
            continue
        if match := re.fullmatch(r"Block\['(.*)'\] error hosts:", line):
            block_id = 0 if block_id is None else block_id + 1
            block_name = match[1]
            task_id = None
            continue
        if match := re.fullmatch(r"Task\[(\d+)\] error hosts:", line):
            task_id = int(match[1])
            continue
        row = {"block_id": block_id, "block_name": block_name, "task_id": task_id}
        if match := re.fullmatch(r"(.+): (\d+) at (.+?)( - ! AVOIDING !)?", line):
            row.update(
                host=match[1],
                errors=int(match[2]),
                last_error_text=match[3],
                avoiding=bool(match[4]),
            )
        else:
            # Preserve unknown report formats for inspection.
            row["text"] = line
        yield row


def job_summary(job: Record) -> Record:
    blocks = job.get("blocks", [])
    return {
        **select(
            job, "id serial name user_name branch priority time_creation time_started time_done"
        ),
        "state": job.get("state", "").strip(),
        "services": sorted({b["service"] for b in blocks if b.get("service")}),
        "tasks_total": sum(b.get("tasks_num", 0) for b in blocks),
        "tasks_done": sum(b.get("p_tasks_done", 0) for b in blocks),
        "tasks_running": job.get("running_tasks_num", 0),
        "tasks_ready": job.get("tasks_ready", 0),
        "tasks_error": job.get("tasks_error", 0),
    }


def job_details(job: Record) -> Record:
    return {
        **job_summary(job),
        **select(
            job,
            "project department description annotation host_name pools time_wait "
            "max_running_tasks max_running_tasks_per_host hosts_mask hosts_mask_exclude "
            "depend_mask depend_mask_global need_os need_memory need_hdd",
        ),
        "blocks": [
            select(
                b,
                "block_num name service parser capacity state tasks_num frame_first frame_last "
                "frames_per_task frames_inc time_started time_done running_tasks_counter "
                "p_percentage p_tasks_done p_tasks_ready p_tasks_error p_tasks_skipped "
                "p_tasks_warning p_tasks_run_time_min p_tasks_run_time_max p_tasks_run_time_sum "
                "p_error_hosts hosts_mask hosts_mask_exclude max_running_tasks "
                "max_running_tasks_per_host need_memory need_hdd working_directory",
            )
            for b in job.get("blocks", [])
        ],
    }


def task_details(block: Record, task: Record, block_id: int, task_id: int) -> Record:
    result = {"block_id": block_id, "task_id": task_id, "state": task.get("state", "").strip()}
    for key, name in (
        ("per", "percent"),
        ("frm", "current_frame"),
        ("pfr", "frame_percent"),
        ("str", "starts"),
        ("err", "errors"),
        ("hst", "host"),
        ("tst", "time_started"),
        ("tdn", "time_done"),
        ("act", "activity"),
    ):
        if key in task:
            result[name] = task[key]
    # BlockData::FNumeric. Explicitly named tasks have no inferred frame range.
    if block.get("flags", 0) & 1:
        step = block["frames_inc"]
        count = block["frames_per_task"]
        first = block["frame_first"] + task_id * count * step
        if step > 0 and count > 0 and first <= block["frame_last"]:
            last = first + min(count - 1, (block["frame_last"] - first) // step) * step
            result.update(frame_first=first, frame_last=last, frames_inc=step)
    return result


def job_progress(
    job: Record, progress: Record, block_id: int | None, state: str | None, offset: int, limit: int
) -> Record:
    blocks = job.get("blocks", [])
    groups = progress.get("progress")
    if (
        progress.get("id") != job["id"]
        or not isinstance(groups, list)
        or len(groups) != len(blocks)
        or any(not isinstance(group, list) for group in groups)
    ):
        raise AfanasyError("Job and progress data are inconsistent. Refresh the job.")
    if block_id is not None and block_id >= len(blocks):
        raise AfanasyError(f"Unknown block index {block_id}")
    indices = range(len(blocks)) if block_id is None else [block_id]
    tasks = (
        task_details(blocks[b], task, b, t)
        for b in indices
        for t, task in enumerate(groups[b])
        if matches_state(task, state)
    )
    return {
        "job_id": job["id"],
        "blocks": [
            {"block_id": b, "name": blocks[b]["name"], **state_counts(groups[b])} for b in indices
        ],
        **page("tasks", tasks, offset, limit),
    }


def render_summary(render: Record) -> Record:
    return {
        **select(
            render,
            "id name pool os user_name capacity_used running_services "
            "idle_time busy_time time_update annotation locked",
        ),
        "state": render.get("state", "").strip(),
        "mode": render_mode(render),
        "paused": matches_state(render, "PAU"),
        "tasks": [
            select(t, "job_id job_name block_num task_num name user_name service time_start")
            for t in render.get("tasks", [])
        ],
    }


def render_resources(render: Record) -> Record:
    resources = render.get("host_resources")
    return {
        **select(render, "id host_name idle_time busy_time tasks_percents"),
        "host_resources": select(
            resources,
            "cpu_num cpu_mhz cpu_temp cpu_loadavg cpu_idle cpu_user cpu_system cpu_iowait "
            "mem_total_mb mem_free_mb mem_cached_mb mem_buffers_mb swap_total_mb swap_used_mb "
            "gpu_string gpu_gpu_util gpu_gpu_temp gpu_mem_total_mb gpu_mem_used_mb "
            "hdd_total_gb hdd_free_gb hdd_busy hdd_rd_kbsec hdd_wr_kbsec net_recv_kbsec "
            "net_send_kbsec hw_info",
        )
        if resources is not None
        else None,
    }
