# SPDX-License-Identifier: Apache-2.0
"""What a coding agent has asked to do and a person has yet to allow (decision 0039).

A coding agent that sets a world up through the operator MCP server defines things freely:
each is a file a person can read and undo. What takes the engine for minutes, spends money
on model calls or weakens a protection waits here until the person says yes, in the portal
or with `mirror mcp approve`. A request is one entry in `.mirror/approvals.json` of the
world it is about; the server that made it reads the answer from the same file.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Literal

from pydantic import BaseModel, Field

from mirrordimensions.errors import MirrorError
from mirrordimensions.hostos.files import write_text
from mirrordimensions.project import Project

FILE = "approvals.json"
KEPT = 50  # answered requests kept, for the record of what was allowed

State = Literal["waiting", "approved", "refused", "withdrawn"]


class Request(BaseModel):
    id: str
    tool: str = Field(description="The tool that asked")
    what: str = Field(description="What it wants to do, in a sentence")
    cost: str = Field(default="", description="What it takes: time, money or a protection")
    asked: str
    state: State = "waiting"
    answered: str = ""


def _now() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _path(project: Project):
    return project.state_dir / FILE


def load(project: Project) -> list[Request]:
    path = _path(project)
    if not path.is_file():
        return []
    try:
        rows = json.loads(path.read_text(encoding="utf-8"))
    except ValueError:
        return []
    return [Request.model_validate(r) for r in rows]


def _save(project: Project, requests: list[Request]) -> None:
    waiting = [r for r in requests if r.state == "waiting"]
    done = [r for r in requests if r.state != "waiting"][-KEPT:]
    kept = sorted([*done, *waiting], key=lambda r: (r.asked, r.id))
    text = json.dumps([r.model_dump() for r in kept], indent=1) + "\n"
    write_text(_path(project), text, owner_only=True)


def ask(project: Project, tool: str, what: str, cost: str = "") -> Request:
    """Record a request and return it, waiting."""
    requests = load(project)
    number = 1 + max((int(r.id) for r in requests if r.id.isdigit()), default=0)
    made = Request(id=str(number), tool=tool, what=what, cost=cost, asked=_now())
    _save(project, [*requests, made])
    return made


def get(project: Project, request_id: str) -> Request:
    found = next((r for r in load(project) if r.id == request_id), None)
    if found is None:
        raise MirrorError(
            f"There is no request {request_id} in this world.",
            "",
            "See what is waiting: mirror mcp approvals",
        )
    return found


def waiting(project: Project) -> list[Request]:
    return [r for r in load(project) if r.state == "waiting"]


def answer(project: Project, request_id: str, state: State) -> Request:
    """Allow or refuse a request that is waiting. One already answered stays as it is."""
    requests = load(project)
    found = next((r for r in requests if r.id == request_id), None)
    if found is None:
        return get(project, request_id)  # raises, with what to do
    if found.state != "waiting":
        raise MirrorError(
            f"Request {request_id} was already {found.state}.",
            f"It asked to: {found.what}",
            "The coding agent asks again if it still wants it.",
        )
    found.state, found.answered = state, _now()
    _save(project, requests)
    return found
