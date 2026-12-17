# afanasy-mcp

A read-only MCP server for monitoring an Afanasy render farm. It uses FastMCP from the Python MCP SDK to communicate with your MCP client over `stdio` and sends JSON `get` requests directly to Afanasy over TCP.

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
| `AFANASY_READ_ONLY` | `true` | Reserved for future management tools. This version only supports read operations, even when set to `false`. |

The server reads settings from its process environment. When your MCP client launches the executable directly, set these variables in the client's `env` field.

To start the server manually, copy [`.env.example`](.env.example) to `.env`, set the farm address in the copy, and run the following command from the project root. Git ignores `.env`.

```powershell
uv run --locked --env-file .env afanasy-mcp
```

## Tools

| Tool | Result |
| --- | --- |
| `get_farm_status` | Job and render node counts by state, task counts, and a breakdown of workload by branch |
| `list_branches` | Branch paths, parents, priorities, and subtree counters, filtered by `name`, `parent`, and `paused` |
| `get_branch` | Scheduling settings, limits, capacity, children, active jobs, and users by `branch_id` or `branch` path |
| `get_branch_log` | Branch log entries by `branch_id` or `branch` path, newest first |
| `list_jobs` | Jobs and their branch paths, newest first, filtered by `user`, `name`, `state`, `service`, and `branch` |
| `get_job` | Job settings, scheduling limits, blocks, and counters for a given `job_id` |
| `get_job_progress` | Block and task states for a given `job_id`, with frame ranges for numeric blocks. Supports `block_id` and `state` filters. |
| `get_job_log` | Job log entries for a given `job_id`, newest first |
| `get_task_output` | Saved output for a given `job_id`, `block_id`, `task_id`, and attempt `number` |
| `list_renders` | Render nodes and their tasks, filtered by `name`, `pool`, and `state` |
| `get_render_resources` | CPU, RAM, GPU, disk, and network metrics by `render_id` or `name`. Offline nodes return `null` for `host_resources`. |
| `list_pools` | Pool hierarchy, limits, and usage, filtered by `name` |
| `list_users` | Afanasy users, activity, and limits, filtered by `name` |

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
