"""Afanasy JSON over TCP. Each request uses its own connection."""

import asyncio
import json
import os
import re
import socket
from typing import Any, Literal, get_args

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

Record = dict[str, Any]
Collection = Literal["jobs", "renders", "pools", "users", "branches"]
JobOperation = Literal[
    "pause",
    "stop",
    "start",
    "restart",
    "delete",
    "restart_errors",
    "restart_warnings",
    "restart_running",
    "restart_skipped",
    "restart_done",
    "restart_pause",
    "reset_trying_next_tasks",
    "reset_error_hosts",
]
TaskOperation = Literal["restart", "skip", "suspend", "continue", "done", "trynext"]
RenderOperation = Literal["heal_sick", "eject_tasks", "eject_tasks_keep_my"]
RenderMode = Literal["NIMBY", "nimby", "free"]
# CGRU libafanasy/msg.cpp: Msg::SizeBufferLimit minus Msg::SizeHeader.
MAX_BODY = (1 << 26) - 12


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="AFANASY_", str_strip_whitespace=True, frozen=True)

    host: str = Field(default="127.0.0.1", min_length=1)
    port: int = Field(default=51000, ge=1, le=65535)
    timeout: float = Field(default=10, gt=0, allow_inf_nan=False)
    read_only: bool = True

    @field_validator("read_only", mode="before")
    @classmethod
    def explicit_boolean(cls, value: Any) -> bool:
        # Do not silently enable writes with aliases like "0", "no" or "off".
        if isinstance(value, bool):
            return value
        if isinstance(value, str) and value.lower() in ("true", "false"):
            return value.lower() == "true"
        raise ValueError("AFANASY_READ_ONLY must be true or false")


class AfanasyError(Exception):
    """An error that can be reported to a tool caller."""


def render_mode(render: Record) -> RenderMode | None:
    state = render.get("state")
    if not isinstance(state, str) or not state.strip():
        return None
    flags = state.split()
    if "NBY" in flags:
        return "NIMBY"
    if "NbY" in flags:
        return "nimby"
    return "free"


def current_user() -> str:
    """Use the OS account, independent of user-supplied environment variables."""
    try:
        if os.name == "nt":
            name = os.getlogin()
        else:
            import pwd

            name = pwd.getpwuid(os.geteuid()).pw_name
    except (OSError, KeyError) as exc:
        raise AfanasyError("Cannot identify the local OS account") from exc
    if not name.strip():
        raise AfanasyError("Empty local OS account name")
    return name.lower()  # CGRU submits jobs with a lowercase username.


def decode_text(body: bytes) -> str:
    # Windows renderers can embed CP1251 output in otherwise UTF-8 JSON.
    # Decode only affected words, preserving UTF-8 job names and other log lines.
    try:
        return body.decode()
    except UnicodeDecodeError:

        def repair(match: re.Match[bytes]) -> bytes:
            word = match[0]
            try:
                word.decode()
                return word
            except UnicodeDecodeError:
                return word.decode("cp1251", errors="replace").encode()

        return re.sub(rb"[\x80-\xff]+", repair, body).decode()


async def read_response(reader: asyncio.StreamReader) -> Record:
    header = await reader.readuntil(b"JSON")
    match = re.fullmatch(rb"AFANASY ([0-9]{1,8}) JSON", header)
    if not match or not 0 < (size := int(match[1])) <= MAX_BODY:
        raise AfanasyError("Invalid Afanasy response header or message size")
    body = await reader.readexactly(size)
    try:
        # Like CGRU's afnetwork.py, tolerate unescaped control characters in task logs.
        data = json.loads(decode_text(body), strict=False)
    except (ValueError, RecursionError) as exc:
        raise AfanasyError("Invalid JSON in Afanasy response") from exc
    if not isinstance(data, dict):
        raise AfanasyError("Expected an object from Afanasy")
    info = data.get("info")
    if isinstance(info, dict) and info.get("kind") == "error":
        raise AfanasyError(str(info.get("text", "Afanasy request failed")))
    if "error" in data:
        raise AfanasyError(str(data["error"]))
    return data


class AfanasyClient:
    def __init__(self, settings: Settings):
        self.settings = settings

    async def get(self, collection: Collection, **params: Any) -> Record:
        return await self._request({"get": {"type": collection, **params}})

    async def _request(self, message: Record) -> Record:
        cfg = self.settings
        if cfg.read_only is not False and message.keys() != {"get"}:
            raise AfanasyError("Only GET requests are allowed in read-only mode")
        body = json.dumps(message, separators=(",", ":")).encode()
        request = f"AFANASY {len(body)} JSON".encode() + body
        sent_action = False
        try:
            async with asyncio.timeout(cfg.timeout):
                reader, writer = await asyncio.open_connection(cfg.host, cfg.port)
                try:
                    writer.write(request)
                    sent_action = "action" in message
                    await writer.drain()
                    return await read_response(reader)
                finally:
                    writer.close()
                    await writer.wait_closed()
        except (OSError, asyncio.IncompleteReadError, asyncio.LimitOverrunError) as exc:
            if sent_action:
                raise AfanasyError(
                    "Connection lost. Action outcome unknown. Check the target before retrying."
                ) from exc
            if isinstance(exc, TimeoutError):
                raise AfanasyError(f"Afanasy query timed out after {cfg.timeout:g}s") from exc
            if isinstance(exc, OSError):
                raise AfanasyError(f"Cannot reach Afanasy at {cfg.host}:{cfg.port}: {exc}") from exc
            raise AfanasyError("Truncated or malformed Afanasy response") from exc

    async def rows(self, collection: Collection, **params: Any) -> list[Record]:
        data = await self.get(collection, **params)
        rows = data.get(collection)
        if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
            raise AfanasyError(f"Expected a list of {collection} from Afanasy")
        return rows

    async def job(self, job_id: int, *, full: bool = False) -> Record:
        params = {"mode": "full"} if full else {}
        jobs = await self.rows("jobs", ids=[job_id], **params)
        if len(jobs) != 1 or jobs[0].get("id") != job_id:
            raise AfanasyError(f"Job {job_id} not found")
        return jobs[0]

    async def _job_target(self, job_id: int, serial: int) -> tuple[Record, Record]:
        if self.settings.read_only is not False:
            raise AfanasyError("Job control requires AFANASY_READ_ONLY=false")
        # Afanasy reserves ID 1 for the system job.
        if type(job_id) is not int or not 1 < job_id < 2**31:
            raise AfanasyError("Invalid or reserved job ID")
        if type(serial) is not int or serial <= 0:
            raise AfanasyError("Invalid job serial")
        owner = current_user()
        host = socket.gethostname()
        if not host:
            raise AfanasyError("Cannot identify the local host")

        # CGRU actions target reusable IDs only. Check a fresh snapshot immediately
        # before the action and never retry it automatically on a transport error.
        job = await self.job(job_id)
        if job.get("user_name") != owner:
            raise AfanasyError("Only jobs owned by the current OS user can be controlled")
        if type(job.get("serial")) is not int or job["serial"] != serial:
            raise AfanasyError("Job serial mismatch. Refresh the job before proceeding.")
        if job.get("locked"):
            raise AfanasyError("Job is locked")
        return job, {
            "type": "jobs",
            "ids": [job_id],
            "user_name": owner,
            "host_name": host,
        }

    @staticmethod
    def _block(job: Record, block_id: int) -> Record:
        blocks = job.get("blocks")
        if (
            type(block_id) is not int
            or not isinstance(blocks, list)
            or not 0 <= block_id < len(blocks)
        ):
            raise AfanasyError("Invalid block index")
        block = blocks[block_id]
        if not isinstance(block, dict) or block.get("block_num", block_id) != block_id:
            raise AfanasyError("Inconsistent block data")
        return block

    async def control_job(
        self, operation: JobOperation, job_id: int, serial: int, *, block_id: int | None = None
    ) -> Record:
        if operation not in get_args(JobOperation):
            raise AfanasyError("Unsupported job operation")
        if block_id is not None and operation != "reset_error_hosts":
            raise AfanasyError("Only reset_error_hosts supports a block target")
        job, action = await self._job_target(job_id, serial)
        if block_id is not None:
            self._block(job, block_id)
            action["block_ids"] = [block_id]
        action["operation"] = {"type": operation}
        return await self._send_job_action(job, action)

    async def control_tasks(
        self, operation: TaskOperation, job_id: int, serial: int, block_id: int, task_ids: list[int]
    ) -> Record:
        if operation not in get_args(TaskOperation):
            raise AfanasyError("Unsupported task operation")
        # Block::tasksOperation treats an empty selection as the entire block and
        # processes valid IDs before reporting an invalid one. Validate all first.
        if (
            not isinstance(task_ids, list)
            or not task_ids
            or any(type(t) is not int or not 0 <= t < 2**31 for t in task_ids)
        ):
            raise AfanasyError("Provide a non-empty list of zero-based task IDs")
        ids = task_ids.copy()
        if len(set(ids)) != len(ids):
            raise AfanasyError("Duplicate task IDs")
        job, action = await self._job_target(job_id, serial)
        count = self._block(job, block_id).get("tasks_num")
        if type(count) is not int or max(ids) >= count:
            raise AfanasyError("Invalid task index or missing block task count")
        action["block_ids"] = [block_id]
        action["operation"] = {"type": operation, "task_ids": ids}
        if operation == "trynext":
            action["operation"]["mode"] = "append"
        return await self._send_job_action(job, action)

    async def _send_job_action(self, job: Record, action: Record) -> Record:
        info = await self._send_action(action)
        result = {
            "job_id": job["id"],
            "serial": job["serial"],
            "user_name": action["user_name"],
            "operation": action["operation"]["type"],
            "acknowledged": True,
            "message": info.get("text"),
        }
        if "block_ids" in action:
            result["block_id"] = action["block_ids"][0]
        if "task_ids" in action["operation"]:
            result["task_ids"] = action["operation"]["task_ids"]
        return result

    async def _send_action(self, action: Record) -> Record:
        response = await self._request({"action": action})
        info = response.get("info")
        if not isinstance(info, dict) or info.get("kind") not in ("log", "info"):
            raise AfanasyError("Unknown action outcome. Check the target before retrying.")
        return info

    async def _render(self, render_id: int, name: str) -> Record:
        rows = await self.rows("renders", ids=[render_id])
        if len(rows) != 1 or rows[0].get("id") != render_id or rows[0].get("name") != name:
            raise AfanasyError("Render ID and name do not match. Refresh list_renders.")
        if render_mode(rows[0]) is None:
            raise AfanasyError("Missing render state in Afanasy response")
        return rows[0]

    async def control_render(
        self,
        render_id: int,
        name: str,
        *,
        mode: RenderMode | None = None,
        user: str | None = None,
        paused: bool | None = None,
        operation: RenderOperation | None = None,
    ) -> Record:
        if self.settings.read_only is not False:
            raise AfanasyError("Render control requires AFANASY_READ_ONLY=false")
        if type(render_id) is not int or not 1 <= render_id < 2**31 or not name.strip():
            raise AfanasyError("A valid render ID and exact name are required")
        params: Record = {}
        if mode is not None:
            if mode not in get_args(RenderMode):
                raise AfanasyError("Invalid render mode")
            # CGRU clears both NIMBY flags when nimby is false. Pause is independent.
            params["NIMBY" if mode == "NIMBY" else "nimby"] = mode != "free"
        if user is not None:
            if mode not in (None, "nimby"):
                raise AfanasyError("Only nimby can be combined with a user change")
            # CGRU 3.4.1 writes this field to JSON without escaping it.
            if (
                not user
                or user != user.strip()
                or not user.isprintable()
                or re.search(r'["\\]', user)
            ):
                raise AfanasyError("Invalid Afanasy username")
            params["user_name"] = user
        if paused is not None:
            if type(paused) is not bool or params:
                raise AfanasyError("Pause must be changed separately")
            params["paused"] = paused
        if operation is not None:
            if params or operation not in get_args(RenderOperation):
                raise AfanasyError("Invalid or combined render operation")
        elif not params:
            raise AfanasyError("No render change requested")

        actor = current_user()
        host = socket.gethostname()
        if not host:
            raise AfanasyError("Cannot identify the local host")
        render = await self._render(render_id, name)
        if render.get("locked"):
            raise AfanasyError("Render is locked")
        action: Record = {
            "type": "renders",
            "ids": [render_id],
            "user_name": actor,
            "host_name": host,
        }
        if operation is None:
            action["params"] = params
        else:
            action["operation"] = {"type": operation}
        info = await self._send_action(action)
        result = {
            "render_id": render_id,
            "name": name,
            "requested": params if operation is None else action["operation"],
            "acknowledged": True,
            "message": info.get("text"),
        }
        try:
            after = await self._render(render_id, name)
        except AfanasyError as exc:
            return {**result, "verified": False, "verification_error": str(exc)}
        state = after["state"].strip()
        actual_mode = render_mode(after)
        actual_paused = "PAU" in state.split()
        if operation == "heal_sick":
            verified = "SIC" not in state.split()
        elif operation in ("eject_tasks", "eject_tasks_keep_my"):
            tasks = after.get("tasks", [])
            verified = tasks == [] and "RUN" not in state.split()
            if operation == "eject_tasks_keep_my":
                result["kept_user"] = actor
                if isinstance(tasks, list) and tasks:
                    verified = all(
                        isinstance(t, dict) and t.get("user_name") == actor for t in tasks
                    )
        else:
            verified = (
                (mode is None or actual_mode == mode)
                and (user is None or after.get("user_name") == user)
                and (paused is None or actual_paused == paused)
            )
        return {
            **result,
            "state": state,
            "mode": actual_mode,
            "user_name": after.get("user_name"),
            "paused": actual_paused,
            "verified": verified,
        }

    async def user(self, user_id: int | None, user: str | None) -> Record:
        if (user_id is None) == (user is None):
            raise AfanasyError("Provide exactly one of user_id or user")
        if user_id is not None:
            rows = await self.rows("users", ids=[user_id])
            matches = [row for row in rows if row.get("id") == user_id]
        else:
            rows = await self.rows("users")
            matches = [row for row in rows if row.get("name") == user]
        if not matches:
            raise AfanasyError(f"User {user_id if user_id is not None else user} not found")
        if len(matches) > 1:
            raise AfanasyError("Ambiguous user. Specify a unique user_id.")
        return matches[0]

    async def resolve_user_id(self, user_id: int | None, user: str | None) -> int:
        if user_id is not None and user is None:
            return user_id
        return (await self.user(user_id, user))["id"]

    async def user_job_ids(self, user_id: int) -> list[int]:
        data = await self.get("users", ids=[user_id], mode="jobs_order")
        # UserAf::writeJobdsOrder returns parallel arrays with one job list per user.
        events = data.get("events")
        order = events.get("jobs_order") if isinstance(events, dict) else None
        if not isinstance(order, dict) or order.get("uids") != [user_id]:
            raise AfanasyError(f"Missing job order for user {user_id}")
        groups = order.get("jids")
        if (
            not isinstance(groups, list)
            or len(groups) != 1
            or not isinstance(groups[0], list)
            or not all(type(jid) is int and jid > 0 for jid in groups[0])
        ):
            raise AfanasyError("Invalid job IDs in Afanasy job order")
        return groups[0]
