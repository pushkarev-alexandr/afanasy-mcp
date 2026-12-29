# afanasy-mcp

An MCP server for monitoring an Afanasy render farm and optionally controlling your own jobs and individual render nodes. It uses FastMCP from the Python MCP SDK, communicates with your MCP client over `stdio`, and sends JSON requests directly to Afanasy over TCP. The default configuration is read-only.

The machine running the MCP server does not need CGRU installed. The message formats have been tested with CGRU 3.4.1.

## Installation

Install Python 3.11 or later and `uv`, then run this command from the project root.

```powershell
uv sync --locked
```

## Connect your MCP client

Select the `stdio` transport and set the command to the absolute path of the executable in your virtual environment. No arguments are required.

For Windows clients that use the `mcpServers` JSON format, adapt this example to your installation path and farm address.

```json
{
  "mcpServers": {
    "afanasy": {
      "command": "D:/ProgrammingProjects/afanasy-mcp/.venv/Scripts/afanasy-mcp.exe",
      "env": {
        "AFANASY_HOST": "127.0.0.1"
      }
    }
  }
}
```

The client starts the MCP server and communicates with it over standard input and output. The server connects to Afanasy when you call a tool.

### Environment variables

| Variable | Default | Description |
| --- | --- | --- |
| `AFANASY_HOST` | `127.0.0.1` | Afanasy server hostname or IP address |
| `AFANASY_PORT` | `51000` | TCP port from 1 to 65535 |
| `AFANASY_TIMEOUT` | `10` | Timeout per request in seconds. Positive fractional values are supported. |
| `AFANASY_READ_ONLY` | `true` | Set to `false` to control the local user's existing jobs and any individual render node. Accepts only `true` or `false` (case-insensitive). |

The server reads settings from its process environment. When your MCP client launches the executable directly, set these variables in the client's `env` field.

To start the server manually, copy [`.env.example`](.env.example) to `.env`, set the farm address in the copy, and run the following command from the project root. Git ignores `.env`.

```powershell
uv run --locked --env-file .env afanasy-mcp
```

## Enable controls

The default configuration exposes 16 monitoring tools. Set `"AFANASY_READ_ONLY": "false"` in the MCP client's `env` and restart the MCP process to enable five job controls and four render controls (25 tools in total). These operations use Afanasy's standard JSON `action` requests. No Afanasy monitor registration or farm restart is required.

### Render node control

**Write access covers any render node, regardless of its assigned user.** Each call targets one machine. Use `list_renders` to obtain its `id` and exact, case-sensitive `name`. Pass them as `render_id` and `name`. The client checks both values immediately before sending the action and rejects locked nodes.

| Tool | Effect |
| --- | --- |
| `set_render_mode` | Set `mode` to `NIMBY`, `nimby`, or `free`. Only `nimby` accepts an optional `user` in the same action. |
| `set_render_user` | Set the Afanasy owner used by `nimby`. Preserve the current mode and pause flag. |
| `pause_render` | Pause scheduling on the node. Running tasks can finish. |
| `unpause_render` | Clear the pause flag. Preserve the current mode and owner. |

The mode is case-sensitive. `NIMBY` blocks new tasks for all users. `nimby` allows only the assigned user's tasks. `free` clears both restrictions. The pause flag is independent, so a node can be both `free` and paused. None of these tools ejects running tasks.

For example, to assign `node-07` to `artist` and enable owner-only scheduling in one action, use the following call after checking the ID and username.

```python
set_render_mode(render_id=7, name="node-07", mode="nimby", user="artist")
```

Use the exact Afanasy login. The server accepts a username directly, so check the spelling with `list_users`. Changing this field does not change the OS login. Use `list_renders(user="artist", mode="nimby")` to find nodes assigned to that user in owner-only mode.

The client sends one action and reads back the node. `acknowledged` means Afanasy accepted the request. `verified` indicates whether the observed fields match the requested changes. If verification fails or the connection drops, check `list_renders` before retrying.

### Job control

| Tool | Effect |
| --- | --- |
| `pause_job` | Prevents new tasks from starting. Running tasks can finish. |
| `stop_job` | Interrupts running tasks, returns them to the queue, and pauses the job. Completed tasks stay complete. |
| `start_job` | Resumes scheduling a paused or stopped job, subject to dependencies and resource limits. |
| `restart_job` | Resets all tasks, including completed tasks. If the job was paused, use `start_job` to resume it. |
| `delete_job` | Permanently removes the job. Running tasks stop and Afanasy may execute configured post commands. |

Each tool targets one existing job. Obtain `id` and `serial` from the same `list_jobs` or `get_job` result. For example, if the job has `id=42` and `serial=7310`, call `pause_job(job_id=42, serial=7310)`. The serial protects against stale IDs that Afanasy has reassigned.

The MCP server identifies the current user from the OS account running the process. It lowercases the account name and compares it exactly with the job's `user_name`. A custom CGRU username that differs from this login will fail the check. Tools cannot override the owner. System job 1 and locked jobs are excluded.

**Ownership checks run in the MCP process.** Run each instance under its user's own OS account. Immediately before sending an action, the client fetches the job again and checks its owner and serial. CGRU 3.4.1 applies the action by ID in a separate request. A change of ownership or ID reuse between these requests cannot be ruled out by the client alone.

An `acknowledged` response means Afanasy processed the request. Stopping tasks and removing a job can take time. If a request times out, check the job state before deciding whether to retry. The client never retries an action automatically.

## Monitoring tools

| Tool | Result |
| --- | --- |
| `get_farm_status` | Job and render node counts by state, task counts, and workload by branch and user |
| `list_branches` | Branch paths, parents, priorities, and subtree counters, filtered by `name`, `parent`, and `paused` |
| `get_branch` | Scheduling settings, limits, capacity, children, active jobs, and users by `branch_id` or `branch` path |
| `get_branch_log` | Branch log entries by `branch_id` or `branch` path, newest first |
| `list_jobs` | Jobs and their branch paths, newest first, filtered by `user`, `name`, `state`, `service`, and `branch` |
| `get_job` | Job settings, scheduling limits, blocks, and counters for a given `job_id` |
| `get_job_progress` | Block and task states for a given `job_id`, with frame ranges for numeric blocks. Supports `block_id` and `state` filters. |
| `get_job_log` | Job log entries for a given `job_id`, newest first |
| `get_task_output` | Saved output for a given `job_id`, `block_id`, `task_id`, and attempt `number` |
| `list_renders` | Render nodes, scheduling modes, pause flags, and tasks, filtered by `name`, `pool`, `state`, `user`, and `mode` |
| `get_render_resources` | CPU, RAM, GPU, disk, and network metrics by `render_id` or `name`. Offline nodes return `null` for `host_resources`. |
| `list_pools` | Pool hierarchy, limits, and usage, filtered by `name` |
| `list_users` | Filtered and sorted users with job counts, running tasks, services, capacity, and limits |
| `get_user` | User activity, workstation, host and pool rules, scheduling, retries, and job retention |
| `get_user_log` | User log entries, newest first |
| `get_user_jobs_order` | Job IDs and summaries in the user's Afanasy order |

### Monitor users

For `get_user`, `get_user_log`, and `get_user_jobs_order`, supply either a numeric `user_id` or an exact, case-sensitive username in `user`. Use `list_users` for partial matches.

| Example | Result |
| --- | --- |
| `list_users(active=True, sort_by="running_capacity_total", descending=True)` | Users running tasks, ranked by capacity in use |
| `list_users(service="nuke", min_priority=50)` | Users running Nuke tasks with a user priority of at least 50 |
| `list_users(has_jobs=True, active=False)` | Users with jobs on the farm and no running tasks |
| `get_user(user="artist")` | Settings and current workload for `artist` |
| `get_user_log(user_id=7, limit=10)` | The ten most recent log entries for user 7 |
| `get_user_jobs_order(user="artist", include_details=False)` | A page of job IDs in Afanasy order |

`list_users` combines all supplied filters before sorting and pagination.

- `name` and `host_name` match substrings without regard to case. The host is the user's workstation.
- `active` checks whether tasks are running now. `active_since` sets an inclusive lower bound on the last activity timestamp in Unix seconds.
- `paused` checks the user's pause flag. `has_jobs` includes completed jobs still on the farm. `service` matches an exact running service name.
- `min_priority` accepts values from 0 to 255. `sort_by` accepts `name`, `id`, `priority`, `time_activity`, `time_register`, `jobs_num`, `running_jobs_num`, `running_tasks_num`, or `running_capacity_total`. The default preserves Afanasy's order. Set `descending=True` to reverse the order.

**Job order.** `get_user_jobs_order` includes finished jobs. By default it returns `job_ids` and a matching `jobs` list with positions starting at 1. Scheduling rules and resource limits can affect which job runs next. Use `list_jobs(user="artist", state="RUN")` to see what is running now.

**Workload shares.** The `users` section of `get_farm_status` counts all registered users, paused users, users with jobs, users running tasks, and users with jobs in the `ERR` state. The `users.by_user` map covers users with jobs and reports job states, task counts, and capacity in use.

- `task_share_pct` is the user's percentage of all running tasks.
- `capacity_share_pct` is the user's percentage of the total Afanasy capacity currently in use. A user can have a 100% share even when many machines are idle.

Both percentages use the same job snapshot. Each defaults to zero when its denominator is zero.

### Explore branches

Branch names are absolute, case-sensitive paths. Use `/` for the root and omit trailing slashes elsewhere. For `get_branch` and `get_branch_log`, supply either a numeric `branch_id` or an exact `branch` path.

| Example | Result |
| --- | --- |
| `list_branches(parent="/")` | Immediate children of the root, including empty branches |
| `list_branches(name="fx", paused=True)` | Paused branches whose paths contain “fx”, ignoring case |
| `get_branch(branch="/Show")` | Branch settings, parent path, immediate children and workload |
| `get_branch_log(branch_id=2, limit=10)` | The ten most recent log entries for branch 2 |
| `list_jobs(branch="/Show")` | Jobs assigned directly to `/Show` |
| `list_jobs(branch="/Show", include_descendants=True, state="RUN")` | Running jobs in `/Show` and its descendants, including `/Show/FX` |

**Branch counters** in `list_branches` and `get_branch` include all descendants. For example, a job in `/Show/FX` contributes to the counters for `/Show/FX`, `/Show`, and `/`. The `active_jobs` list contains unfinished jobs assigned directly to the selected branch. The `active_users` list contains users running tasks directly there. Capacity values use Afanasy scheduling units.

**Farm totals** in `get_farm_status` count each job once. The `branches` section reports the total number of branches including the root, the number paused, and how many have running jobs or jobs with errors. Its `by_branch` map groups jobs, tasks, and running capacity by their direct path. Only paths with assigned jobs appear in this map.

### Filters and state flags

The `name` filter matches a substring regardless of case. The `user`, `pool`, and `service` filters require an exact match. The `state` filter accepts one case-sensitive flag. A job or node can have several flags, so the counts in `by_state` can add up to more than `total`.

| Flag | Job | Render node |
| --- | --- | --- |
| `RDY` | Ready | — |
| `RUN` | Running | Busy |
| `DON` | Done | — |
| `ERR` | Error | — |
| `OFF` | Paused | Offline |
| `ONL` | — | Online |
| `PAU` | — | Paused |
| `NbY` | — | Accepts jobs from the owner only |
| `NBY` | — | Blocks jobs from all users |

The `online_idle` count includes every online node without the `RUN` flag. Some of these nodes may be paused or restricted.

### Pagination and timestamps

List tools accept a `limit` from 1 to 100 and an `offset` starting at 0. To fetch the next page, pass the previous response's `next_offset` as `offset`. A `null` value means you have reached the last page.

The MCP server fetches fresh data on each call, then filters and paginates it locally. Timestamps are Unix seconds.

## Investigate a failed task

1. Call `list_jobs(state="ERR")` and find the job's `id`.
2. Pass that ID as `job_id` to `get_job_progress` with `state="ERR"`. The filter applies to individual tasks. Block summaries still include all tasks in each block.
3. Call `get_task_output` with the same `job_id` and the returned `block_id` and `task_id`. Both indices start at zero. The task index can differ from the frame number.

Attempts start at 1. The default `number=0` requests the latest attempt. If a task is running, you can request saved output from a previous attempt. Live output requires an Afanasy monitor and is unavailable in this version.

`get_task_output` reads from the end of the output. It returns up to `max_chars` characters per call, with a default of 8,000 and a maximum of 50,000. For this tool, `offset` counts characters from the end.

Job details omit commands and environment variables. Logs and task output can still contain internal paths and other sensitive information. Choose an MCP client you trust with this data.

## Development checks

```powershell
uv run --locked pytest -q
uv run --locked ruff check .
uv run --locked ruff format --check .
```

The tests mock TCP connections and Afanasy responses. They run offline without starting the MCP server.
