"""Compact monitoring data for MCP. Keep commands and job environments out of results."""

from collections import Counter, defaultdict
from collections.abc import Iterable

from .client import AfanasyError, Record


def select(row: Record, fields: str) -> Record:
    return {key: row[key] for key in fields.split() if key in row}


def matches_name(value: str, name: str | None) -> bool:
    return name is None or name.casefold() in value.casefold()


def matches_state(row: Record, state: str | None) -> bool:
    # Render flags NbY and NBY have distinct meanings.
    return state is None or state in row.get("state", "").split()


def page(key: str, rows: Iterable[Record], offset: int, limit: int) -> Record:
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


def branch_stats(branches: list[Record], jobs: list[Record]) -> Record:
    # Afanasy's branch counters include descendants. Group jobs by their own path
    # so a task on /show/shot contributes to exactly one row in the farm overview.
    direct = defaultdict(list)
    for job in jobs:
        if job.get("branch"):
            direct[job["branch"]].append(job)

    by_branch = {
        path: {
            "jobs": state_counts(group),
            "tasks": task_counts(group),
            "running_capacity_total": sum(j.get("running_capacity_total", 0) for j in group),
        }
        for path, group in sorted(direct.items())
    }
    return {
        "total": len(branches),
        "paused": sum(bool(b.get("paused")) for b in branches),
        "running": sum("RUN" in stats["jobs"]["by_state"] for stats in by_branch.values()),
        "with_errors": sum("ERR" in stats["jobs"]["by_state"] for stats in by_branch.values()),
        "by_branch": by_branch,
    }


def farm_status(jobs: list[Record], renders: list[Record], branches: list[Record]) -> Record:
    return {
        "jobs": state_counts(jobs),
        "renders": state_counts(renders),
        "online_idle": sum(
            matches_state(r, "ONL") and not matches_state(r, "RUN") for r in renders
        ),
        "tasks": task_counts(jobs),
        "branches": branch_stats(branches, jobs),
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
            "idle_time busy_time time_update annotation",
        ),
        "state": render.get("state", "").strip(),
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
