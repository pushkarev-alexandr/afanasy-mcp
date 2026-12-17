"""Afanasy JSON over TCP. Each GET uses its own connection."""

import asyncio
import json
import re
from typing import Any, Literal

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

Record = dict[str, Any]
Collection = Literal["jobs", "renders", "pools", "users", "branches"]
# CGRU libafanasy/msg.cpp: Msg::SizeBufferLimit minus Msg::SizeHeader.
MAX_BODY = (1 << 26) - 12


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="AFANASY_", str_strip_whitespace=True, frozen=True)

    host: str = Field(default="127.0.0.1", min_length=1)
    port: int = Field(default=51000, ge=1, le=65535)
    timeout: float = Field(default=10, gt=0, allow_inf_nan=False)
    read_only: bool = True  # Reserved for write tools. This client only implements GET.


class AfanasyError(Exception):
    """An error that can be reported to a tool caller."""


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
        body = json.dumps({"get": {"type": collection, **params}}, separators=(",", ":")).encode()
        request = f"AFANASY {len(body)} JSON".encode() + body
        cfg = self.settings
        try:
            async with asyncio.timeout(cfg.timeout):
                reader, writer = await asyncio.open_connection(cfg.host, cfg.port)
                try:
                    writer.write(request)
                    await writer.drain()
                    return await read_response(reader)
                finally:
                    writer.close()
                    await writer.wait_closed()
        except TimeoutError as exc:
            raise AfanasyError(f"Afanasy query timed out after {cfg.timeout:g}s") from exc
        except (asyncio.IncompleteReadError, asyncio.LimitOverrunError) as exc:
            raise AfanasyError("Truncated or malformed Afanasy response") from exc
        except OSError as exc:
            raise AfanasyError(f"Cannot reach Afanasy at {cfg.host}:{cfg.port}: {exc}") from exc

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
