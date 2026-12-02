# SPDX-License-Identifier: Apache-2.0
"""The work queue's tools (decision 0036): an MCP server over the industry's desk, so an
agent that works through tools, such as a desktop app, can do the use cases. The tool
list and what each tool calls are generated from the same words as the desk itself."""

from __future__ import annotations

from typing import Any

from mirrordimensions.usecases import desk as desk_mod
from mirrordimensions.usecases.model import Desk

BASE = "/api/v1"
SUFFIX = "tools"


def app_id(desk: Desk) -> str:
    return f"{desk.id}-{SUFFIX}"


def _word(phrase: str) -> str:
    return phrase.strip().lower().replace(" ", "_").replace("-", "_")


def names(desk: Desk) -> dict[str, str]:
    one, many = _word(desk.case), _word(desk.cases)
    return {
        "list": f"list_{many}",
        "get": f"get_{one}",
        "open": f"open_{one}",
        "update": f"update_{one}",
        "resolve": f"resolve_{one}",
        "delete": f"delete_{one}",
        "notes": f"list_{one}_notes",
        "note": f"add_{one}_note",
    }


def export(desk: Desk, domain: str) -> dict[str, Any]:
    """The tool list, in the form a production server's export has."""
    schemas = desk_mod.document(desk, domain)["components"]["schemas"]
    writable: dict[str, Any] = schemas["CaseChange"]["properties"]
    number = {
        "type": "string",
        "description": f"The {desk.case}'s number, such as {desk.prefix}-2041.",
    }
    n = names(desk)

    def tool(
        key: str,
        title: str,
        about: str,
        props: dict[str, Any],
        need: list[str],
        *,
        read: bool = False,
        gone: bool = False,
    ) -> dict[str, Any]:
        made: dict[str, Any] = {
            "name": n[key],
            "title": title,
            "description": about,
            "inputSchema": {"type": "object", "properties": props, "required": need},
        }
        if read:
            made["annotations"] = {"readOnlyHint": True}
        if gone:
            made["annotations"] = {"destructiveHint": True}
        return made

    text = {"type": "string"}
    return {
        "serverInfo": {"name": app_id(desk), "version": "3.2.0"},
        "protocolVersions": ["2026-07-28", "2025-11-25", "2025-06-18"],
        "instructions": f"Tools for the {desk.title}. Act only on work assigned to you.",
        "tools": [
            tool(
                "list",
                f"List {desk.cases}",
                f"Lists {desk.cases} in the {desk.title}, newest first. Filter by status, "
                "assignee, category or words in the subject.",
                {
                    "status": writable["status"],
                    "assignee": {**text, "description": "A username."},
                    "category": writable["category"],
                    "q": {**text, "description": "Words to look for."},
                    "limit": {"type": "integer", "minimum": 1, "maximum": 100},
                },
                [],
                read=True,
            ),
            tool(
                "get",
                f"Read a {desk.case}",
                f"Reads one {desk.case}.",
                {"id": number},
                ["id"],
                read=True,
            ),
            tool(
                "open",
                f"Open a {desk.case}",
                f"Opens a new {desk.case}.",
                {"fields": {"type": "object", "properties": writable, "required": ["subject"]}},
                ["fields"],
            ),
            tool(
                "update",
                f"Change a {desk.case}",
                f"Changes fields of a {desk.case}. Only the fields given change.",
                {"id": number, "changes": {"type": "object", "properties": writable}},
                ["id", "changes"],
            ),
            tool(
                "resolve",
                f"Resolve a {desk.case}",
                f"Marks a {desk.case} resolved.",
                {"id": number},
                ["id"],
            ),
            tool(
                "delete",
                f"Delete a {desk.case}",
                f"Deletes a {desk.case} for good.",
                {"id": number},
                ["id"],
                gone=True,
            ),
            tool(
                "notes",
                "List notes",
                f"Lists the notes on a {desk.case}.",
                {"id": number},
                ["id"],
                read=True,
            ),
            tool(
                "note",
                "Add a note",
                f"Adds a note to a {desk.case}.",
                {"id": number, "body": {**text, "description": "The note."}},
                ["id", "body"],
            ),
        ],
    }


def surfaces(desk: Desk) -> dict[str, Any]:
    """What each tool calls in the desk (decision 0009)."""
    n = names(desk)
    cases = f"{BASE}/{desk.path}"
    one = f"{cases}/{{id}}"
    resource = f"{_word(desk.case)}:{{id}}"

    def step(method: str, path: str, **more: Any) -> list[dict[str, Any]]:
        return [{"app": desk.id, "method": method, "path": path, **more}]

    listing = {k: f"{{{k}|}}" for k in ("status", "assignee", "category", "q", "limit")}
    return {
        "endpoint": "/mcp",
        "backends": {desk.id: {"auth": "Bearer"}},
        "tools": {
            n["list"]: {
                "access": "read",
                "sentence": f"Lists {desk.cases}",
                "steps": step("GET", cases, query=listing),
            },
            n["get"]: {
                "access": "read",
                "resource": resource,
                "sentence": f"Reads {desk.case} {{id}}",
                "steps": step("GET", one),
            },
            n["open"]: {
                "access": "write",
                "sentence": f"Opens a {desk.case}",
                "steps": step("POST", cases, body="{fields}"),
            },
            n["update"]: {
                "access": "write",
                "resource": resource,
                "sentence": f"Changes {desk.case} {{id}}",
                "steps": step("PATCH", one, body="{changes}"),
            },
            n["resolve"]: {
                "access": "write",
                "resource": resource,
                "sentence": f"Resolves {desk.case} {{id}}",
                "steps": step("POST", f"{one}/resolve"),
            },
            n["delete"]: {
                "access": "write",
                "resource": resource,
                "sentence": f"Deletes {desk.case} {{id}}",
                "steps": step("DELETE", one),
            },
            n["notes"]: {
                "access": "read",
                "resource": resource,
                "sentence": f"Reads the notes on {desk.case} {{id}}",
                "steps": step("GET", f"{one}/{desk_mod.NOTES}"),
            },
            n["note"]: {
                "access": "write",
                "resource": resource,
                "sentence": f"Adds a note to {desk.case} {{id}}",
                "steps": step("POST", f"{one}/{desk_mod.NOTES}", body={"body": "{body}"}),
            },
        },
    }


def app_lines(desk: Desk, domain: str) -> list[str]:
    """The tools' server as it is written into mirror.yaml."""
    tid = app_id(desk)
    return [
        f"- id: {tid}",
        "  kind: mcp-server",
        f"  hostname: {tid}.{domain}",
        "  visibility: granted",
        "  serves:",
        f"    tools_from: {{file: tools/{tid}.tools.json}}",
        f"    surfaces: tools/{tid}.surfaces.yaml",
        f"    backed_by: [{desk.id}]",
    ]
