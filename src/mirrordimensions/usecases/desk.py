# SPDX-License-Identifier: Apache-2.0
"""The work queue the built-in use cases run on (decision 0035): a description of the
project's own making, not any vendor's, named in the industry's words. It is given to a
described service (decision 0034) like a description an admin wrote."""

from __future__ import annotations

from typing import Any

from mirrordimensions.usecases.model import Desk

STATUSES = ["open", "pending", "resolved", "closed"]
PRIORITIES = ["low", "normal", "high", "urgent"]
NOTES = "notes"


def _one(path: str) -> str:
    """The parent's name in a note's own field: claims -> claim_id."""
    from mirrordimensions.twins.base import singular_of

    return singular_of(path).replace("-", "_")


def note_parent(desk: Desk) -> str:
    return f"{_one(desk.path)}_id"


def party_field(desk: Desk) -> str:
    return f"{_one(desk.party_path)}_id"


def ref(name: str) -> dict[str, Any]:
    return {"$ref": f"#/components/schemas/{name}"}


def json(schema: dict[str, Any]) -> dict[str, Any]:
    return {"content": {"application/json": {"schema": schema}}}


def document(desk: Desk, domain: str) -> dict[str, Any]:
    """The desk's OpenAPI description for one company."""
    # The address names the record by the field a note keeps it in (claim_id), so that a
    # note under a claim says which claim it is on.
    key = note_parent(desk)
    case_id = {"name": key, "in": "path", "required": True, "schema": {"type": "string"}}
    writable: dict[str, Any] = {
        "subject": {"type": "string", "minLength": 3, "maxLength": 200},
        "description": {"type": "string"},
        "status": {"type": "string", "enum": STATUSES},
        "priority": {"type": "string", "enum": PRIORITIES},
        "category": {"type": "string", "enum": list(desk.categories)},
        "assignee": {"type": "string", "nullable": True},
        party_field(desk): {"type": "integer", "nullable": True},
        "amount": {"type": "number", "nullable": True},
        "approved": {"type": "boolean"},
        "reference": {"type": "string", "nullable": True},
    }
    problem: dict[str, Any] = {
        "description": "What went wrong",
        **json(
            {
                "type": "object",
                "properties": {"error": {"type": "string"}, "message": {"type": "string"}},
            }
        ),
    }
    cases, parties = f"/{desk.path}", f"/{desk.party_path}"
    return {
        "openapi": "3.0.3",
        "info": {"title": desk.title, "version": "3.2"},
        "servers": [{"url": f"https://{desk.id}.{domain}/api/v1"}],
        "security": [{"token": []}],
        "paths": {
            cases: {
                "get": {
                    "operationId": "listCases",
                    "summary": f"Lists {desk.cases}",
                    "parameters": [
                        {"name": n, "in": "query", "schema": {"type": "string"}}
                        for n in ("status", "priority", "category", "assignee", "q")
                    ]
                    + [
                        {"name": n, "in": "query", "schema": {"type": "integer"}}
                        for n in ("limit", "offset")
                    ],
                    "responses": {
                        "200": {
                            "description": "A page",
                            **json(
                                {
                                    "type": "object",
                                    "properties": {
                                        "items": {"type": "array", "items": ref("Case")},
                                        "total": {"type": "integer"},
                                        "limit": {"type": "integer"},
                                        "offset": {"type": "integer"},
                                    },
                                }
                            ),
                        }
                    },
                },
                "post": {
                    "operationId": "createCase",
                    "summary": f"Opens a {desk.case}",
                    "requestBody": {"required": True, **json(ref("NewCase"))},
                    "responses": {
                        "201": {"description": "Created", **json(ref("Case"))},
                        "422": problem,
                    },
                },
            },
            f"{cases}/{{{key}}}": {
                "parameters": [case_id],
                "get": {
                    "operationId": "getCase",
                    "summary": f"Reads {desk.case} {{id}}",
                    "responses": {
                        "200": {"description": "It", **json(ref("Case"))},
                        "404": problem,
                    },
                },
                "patch": {
                    "operationId": "updateCase",
                    "summary": f"Changes {desk.case} {{{key}}}",
                    "requestBody": {"required": True, **json(ref("CaseChange"))},
                    "responses": {"200": {"description": "It", **json(ref("Case"))}},
                },
                "delete": {
                    "operationId": "deleteCase",
                    "summary": f"Deletes {desk.case} {{{key}}}",
                    "responses": {"204": {"description": "Gone"}},
                },
            },
            f"{cases}/{{{key}}}/resolve": {
                "post": {
                    "operationId": "resolveCase",
                    "summary": f"Resolves {desk.case} {{{key}}}",
                    "parameters": [case_id],
                    "responses": {"200": {"description": "It", **json(ref("Case"))}},
                }
            },
            f"{cases}/{{{key}}}/{NOTES}": {
                "parameters": [case_id],
                "get": {
                    "operationId": "listNotes",
                    "summary": f"Lists the notes on {desk.case} {{{key}}}",
                    "responses": {
                        "200": {
                            "description": "Its notes",
                            **json({"type": "array", "items": ref("Note")}),
                        }
                    },
                },
                "post": {
                    "operationId": "addNote",
                    "summary": f"Adds a note to {desk.case} {{{key}}}",
                    "requestBody": {
                        "required": True,
                        **json(
                            {
                                "type": "object",
                                "required": ["body"],
                                "additionalProperties": False,
                                "properties": {"body": {"type": "string", "minLength": 1}},
                            }
                        ),
                    },
                    "responses": {"201": {"description": "Created", **json(ref("Note"))}},
                },
            },
            parties: {
                "get": {
                    "operationId": "listParties",
                    "summary": f"Lists {desk.party_path.replace('-', ' ')}",
                    "parameters": [{"name": "q", "in": "query", "schema": {"type": "string"}}],
                    "responses": {
                        "200": {
                            "description": "All of them",
                            **json({"type": "array", "items": ref("Party")}),
                        }
                    },
                }
            },
            f"{parties}/{{id}}": {
                "get": {
                    "operationId": "getParty",
                    "summary": f"Reads {desk.party} {{id}}",
                    "parameters": [
                        {
                            "name": "id",
                            "in": "path",
                            "required": True,
                            "schema": {"type": "integer"},
                        }
                    ],
                    "responses": {"200": {"description": "It", **json(ref("Party"))}},
                }
            },
        },
        "components": {
            "securitySchemes": {"token": {"type": "http", "scheme": "bearer"}},
            "schemas": {
                "NewCase": {
                    "type": "object",
                    "required": ["subject"],
                    "additionalProperties": False,
                    "properties": writable,
                },
                "CaseChange": {
                    "type": "object",
                    "additionalProperties": False,
                    "properties": writable,
                },
                "Case": {
                    "type": "object",
                    "required": ["id", "subject", "status", "priority", "approved", "created_at"],
                    "properties": {
                        "id": {
                            "type": "string",
                            "example": f"{desk.prefix}-2041",
                            "readOnly": True,
                        },
                        **writable,
                        "status": {"type": "string", "enum": STATUSES, "default": "open"},
                        "priority": {"type": "string", "enum": PRIORITIES, "default": "normal"},
                        "approved": {"type": "boolean", "default": False},
                        "reporter": {"type": "string", "readOnly": True},
                        "created_at": {"type": "string", "format": "date-time", "readOnly": True},
                        "updated_at": {"type": "string", "format": "date-time", "readOnly": True},
                        "resolved_at": {"type": "string", "format": "date-time", "nullable": True},
                    },
                },
                "Note": {
                    "type": "object",
                    "properties": {
                        "id": {"type": "integer", "readOnly": True},
                        note_parent(desk): {"type": "string", "readOnly": True},
                        "author": {"type": "string", "readOnly": True},
                        "body": {"type": "string"},
                        "created_at": {"type": "string", "format": "date-time", "readOnly": True},
                    },
                },
                "Party": {
                    "type": "object",
                    "properties": {
                        "id": {"type": "integer"},
                        "name": {"type": "string"},
                        "email": {"type": "string", "format": "email"},
                        "phone": {"type": "string"},
                        "active": {"type": "boolean"},
                    },
                },
            },
        },
    }


BEHAVIOR = [{"on": "resolveCase", "set": {"status": "resolved"}}]
