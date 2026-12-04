# SPDX-License-Identifier: Apache-2.0
"""A system built from a description (decision 0034): what is read from an OpenAPI file,
what the service does with it, and how it joins the world's checks."""

from __future__ import annotations

import json
import threading
import urllib.error
import urllib.request
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from ruamel.yaml import YAML
from typer.testing import CliRunner

from mirrordimensions.cli.app import app
from mirrordimensions.config.manifest import Manifest
from mirrordimensions.config.openapi import as_openapi3
from mirrordimensions.errors import MirrorError
from mirrordimensions.network import sandbox
from mirrordimensions.runner import coverage, evaluate
from mirrordimensions.service.project import render_manifest
from mirrordimensions.twins.base import get_twin
from mirrordimensions.twins.described import records, server, spec
from mirrordimensions.twins.described.adapter import Described, timeless
from mirrordimensions.twins.described.load import load, with_records
from mirrordimensions.world.generate import generate
from mirrordimensions.world.names import suggest_company

FIXTURE = Path(__file__).resolve().parent.parent / "fixtures" / "described" / "helpdesk.yaml"
BEHAVIOR = [
    {"on": "closeTicket", "set": {"status": "closed"}},
    {
        "on": "updateTicket",
        "transitions": {
            "status": {"open": ["pending", "closed"], "pending": ["open", "closed"], "closed": []}
        },
    },
]


def _doc() -> Any:
    return YAML(typ="safe").load(FIXTURE.read_text(encoding="utf-8"))  # pyright: ignore[reportUnknownMemberType]


def _manifest(seed: int = 48213) -> Manifest:
    text = render_manifest("northfield-ops", suggest_company(seed), seed)
    return Manifest.model_validate(YAML(typ="safe").load(text))  # pyright: ignore[reportUnknownMemberType]


def _compiled() -> dict[str, Any]:
    made = spec.compile_spec(_doc(), "helpdesk.yaml")
    spec.apply_behavior(made, BEHAVIOR, "helpdesk")
    made["records"] = records.generate(made, generate(_manifest()), 7, "helpdesk")
    return made


def test_a_description_is_read_into_collections_operations_and_surfaces() -> None:
    made = spec.compile_spec(_doc(), "helpdesk.yaml")
    assert made["title"] == "Northfield Helpdesk" and made["base_path"] == "/api/v2"
    assert made["auth"] == {"kind": "bearer", "header": "Authorization"}
    # Errors are worded the way the description words its own.
    assert made["error"] == {
        "wrap": "error",
        "message": "detail",
        "code": "code",
        "code_type": "string",
    }
    tickets, comments = made["collections"]["tickets"], made["collections"]["comments"]
    assert tickets["item"] == "/tickets/{ticketId}" and tickets["id"] == "id"
    assert tickets["id_type"] == "string" and tickets["envelope"] == "items"
    assert comments["parent"] == {
        "collection": "tickets",
        "param": "ticketId",
        "field": "ticket_id",
    }
    assert made["collections"]["customers"]["id_type"] == "integer"
    roles = {op["id"]: (op["role"], op["collection"]) for op in made["operations"]}
    assert roles == {
        "listTickets": ("list", "tickets"),
        "createTicket": ("create", "tickets"),
        "getTicket": ("read", "tickets"),
        "updateTicket": ("update", "tickets"),
        "deleteTicket": ("delete", "tickets"),
        "closeTicket": ("action", "tickets"),
        "listComments": ("list", "comments"),
        "addComment": ("create", "comments"),
        "listCustomers": ("list", "customers"),
        "getCustomer": ("read", "customers"),
        "serviceStatus": ("other", None),
    }
    by_id = {op["id"]: op for op in made["operations"]}
    assert by_id["createTicket"]["status"] == 201 and by_id["createTicket"]["invalid"] == 422
    assert by_id["serviceStatus"]["open"] is True and by_id["getTicket"]["open"] is False
    # What the gateway knows the service by: a resource and an access for each operation.
    surfaces = {s["id"]: s for s in made["surfaces"]}
    assert surfaces["getTicket"]["match"] == {"method": "GET", "path": "/api/v2/tickets/{ticketId}"}
    assert surfaces["getTicket"]["resource"] == "tickets:{ticketId}"
    assert surfaces["updateTicket"]["access"] == "write"
    assert surfaces["listTickets"]["output"]["exposes"] == {
        "each": "items.[]",
        "resource": "tickets:{id}",
    }
    assert surfaces["createTicket"]["sentence"] == "Opens a ticket"
    assert surfaces["getTicket"]["sentence"] == "Reads ticket {ticketId}"
    # The same file gives the same result.
    assert spec.compile_spec(_doc(), "helpdesk.yaml") == made


def _swagger2() -> dict[str, Any]:
    """A small helpdesk described the older way, with each thing 2.0 says differently."""
    ticket = {
        "type": "object",
        "required": ["subject"],
        "properties": {
            "id": {"type": "integer"},
            "subject": {"type": "string"},
            "status": {"type": "string", "enum": ["open", "closed"]},
        },
    }
    return {
        "swagger": "2.0",
        "info": {"title": "Helpdesk", "version": "1"},
        "host": "desk.northfield-logistics.com",
        "basePath": "/api/v1",
        "schemes": ["https"],
        "securityDefinitions": {"key": {"type": "apiKey", "in": "header", "name": "X-Desk-Key"}},
        "security": [{"key": []}],
        "parameters": {
            "ticketId": {"name": "ticketId", "in": "path", "required": True, "type": "integer"}
        },
        "responses": {
            "Missing": {
                "description": "No such ticket",
                "schema": {"$ref": "#/definitions/Problem"},
            }
        },
        "definitions": {
            "Ticket": ticket,
            "Problem": {"type": "object", "properties": {"message": {"type": "string"}}},
        },
        "paths": {
            "/tickets": {
                "get": {
                    "operationId": "listTickets",
                    "parameters": [{"name": "limit", "in": "query", "type": "integer"}],
                    "responses": {
                        "200": {
                            "description": "",
                            "schema": {"type": "array", "items": {"$ref": "#/definitions/Ticket"}},
                        }
                    },
                },
                "post": {
                    "operationId": "createTicket",
                    "parameters": [
                        {"name": "body", "in": "body", "schema": {"$ref": "#/definitions/Ticket"}}
                    ],
                    "responses": {
                        "201": {"description": "", "schema": {"$ref": "#/definitions/Ticket"}}
                    },
                },
            },
            "/tickets/{ticketId}": {
                "parameters": [{"$ref": "#/parameters/ticketId"}],
                "get": {
                    "operationId": "getTicket",
                    "responses": {
                        "200": {"description": "", "schema": {"$ref": "#/definitions/Ticket"}},
                        "404": {"$ref": "#/responses/Missing"},
                    },
                },
            },
            "/attachments": {
                "post": {
                    "operationId": "addAttachment",
                    "consumes": ["multipart/form-data"],
                    "parameters": [
                        {"name": "file", "in": "formData", "type": "file", "required": True},
                        {"name": "note", "in": "formData", "type": "string"},
                    ],
                    "responses": {"204": {"description": ""}},
                }
            },
        },
    }


def test_a_swagger_2_description_is_read_as_the_openapi_3_one_it_is() -> None:
    doc = as_openapi3(_swagger2())
    assert doc["openapi"].startswith("3.")
    assert doc["servers"] == [{"url": "https://desk.northfield-logistics.com/api/v1"}]
    assert "Ticket" in doc["components"]["schemas"]
    created = doc["paths"]["/tickets"]["post"]
    assert created["requestBody"]["content"]["application/json"]["schema"] == {
        "$ref": "#/components/schemas/Ticket"
    }
    assert "parameters" not in created  # its body is no longer a parameter
    upload = doc["paths"]["/attachments"]["post"]["requestBody"]["content"]
    assert upload["multipart/form-data"]["schema"]["properties"]["file"]["format"] == "binary"
    assert upload["multipart/form-data"]["schema"]["required"] == ["file"]
    # A description already in the newer form is given back as it is.
    assert as_openapi3(_doc()) == _doc()

    made = spec.compile_spec(_swagger2(), "old.json")
    assert made["base_path"] == "/api/v1"
    assert made["auth"] == {"kind": "header", "header": "X-Desk-Key"}
    assert made["error"]["message"] == "message"
    assert made["unresolved"] == []
    tickets = made["collections"]["tickets"]
    assert (tickets["item"], tickets["param"], tickets["id_type"]) == (
        "/tickets/{ticketId}",
        "ticketId",
        "integer",
    )
    ops = {op["id"]: op for op in made["operations"]}
    assert (ops["createTicket"]["role"], ops["createTicket"]["status"]) == ("create", 201)
    assert ops["createTicket"]["request"]["required"] == ["subject"]
    assert (ops["listTickets"]["role"], ops["listTickets"]["limit"]) == ("list", "limit")
    assert ops["getTicket"]["role"] == "read"

    # And it answers: a ticket made is a ticket read back.
    service = server.Service({**made, "records": {}, "seed": 3})
    token = service.add_user({"username": "ops", "email": "", "grants": None})
    headers = {"X-Desk-Key": token, "Content-Type": "application/json"}
    body = json.dumps({"subject": "Scanner offline at dock 4"}).encode()
    status, ticket, _ = server.answer(service, "POST", "/api/v1/tickets", headers, body)
    assert status == 201 and ticket["subject"] == "Scanner offline at dock 4"
    status, again, _ = server.answer(
        service, "GET", f"/api/v1/tickets/{ticket['id']}", headers, b""
    )
    assert status == 200 and again == ticket


def test_a_reference_to_a_missing_shape_is_read_as_unknown_and_reported() -> None:
    doc = _doc()
    first = next(iter(doc["paths"].values()))
    op = next(v for k, v in first.items() if k in ("get", "post"))
    code = next(iter(op["responses"]))
    op["responses"][code] = {
        "description": "",
        "content": {"application/json": {"schema": {"$ref": "#/components/schemas/Gone"}}},
    }
    made = spec.compile_spec(doc, "helpdesk.yaml")
    assert made["unresolved"] == ["#/components/schemas/Gone"]
    assert spec.compile_spec(_doc(), "helpdesk.yaml")["unresolved"] == []


def test_a_description_split_across_files_is_refused_not_built_hollow() -> None:
    # A path, or an operation, kept in another file: nothing is behind it here.
    by_path = {"openapi": "3.0.3", "paths": {"/a": {"$ref": "paths/a.yaml"}}}
    with pytest.raises(MirrorError, match="split across several"):
        spec.compile_spec(by_path, "split.yaml")
    by_operation = {"openapi": "3.0.3", "paths": {"/a": {"get": {"$ref": "ops/a.yaml"}}}}
    with pytest.raises(MirrorError, match="outside the file"):
        spec.compile_spec(by_operation, "split.yaml")
    # A path kept elsewhere in the same file is followed.
    local = {
        "openapi": "3.0.3",
        "paths": {"/a": {"$ref": "#/components/pathItems/a"}},
        "components": {"pathItems": {"a": {"get": {"responses": {"204": {"description": ""}}}}}},
    }
    assert [op["path"] for op in spec.compile_spec(local, "local.yaml")["operations"]] == ["/a"]
    with pytest.raises(MirrorError, match="no operations"):
        spec.compile_spec({"openapi": "3.0.3", "paths": {"/a": {"summary": "x"}}}, "bare.yaml")


def test_a_description_that_cannot_be_used_is_refused_with_the_reason() -> None:
    with pytest.raises(MirrorError, match="not an OpenAPI description"):
        spec.compile_spec({"swaggerVersion": "1.2", "apis": []}, "older.json")
    with pytest.raises(MirrorError, match="no paths"):
        spec.compile_spec({"swagger": "2.0", "paths": {}}, "old.json")
    with pytest.raises(MirrorError, match="no paths"):
        spec.compile_spec({"openapi": "3.0.3", "info": {"title": "x"}}, "empty.yaml")
    # Nothing outside the file is opened, least of all fetched.
    remote = {
        "openapi": "3.0.3",
        "paths": {
            "/a": {
                "get": {
                    "responses": {
                        "200": {
                            "description": "",
                            "content": {
                                "application/json": {
                                    "schema": {"$ref": "https://schemas.example.org/a.json"}
                                }
                            },
                        }
                    }
                }
            }
        },
    }
    with pytest.raises(MirrorError, match="outside the file"):
        spec.compile_spec(remote, "remote.yaml")
    made = spec.compile_spec(_doc(), "helpdesk.yaml")
    with pytest.raises(MirrorError, match="does not hold"):
        spec.apply_behavior(made, [{"on": "reopenTicket", "set": {}}], "helpdesk")
    with pytest.raises(MirrorError, match="acts on no record"):
        spec.apply_behavior(made, [{"on": "serviceStatus", "set": {"open": False}}], "helpdesk")
    # A shape that holds itself does not loop.
    loop = {
        "openapi": "3.1.0",
        "paths": {
            "/nodes": {
                "get": {
                    "responses": {
                        "200": {
                            "description": "",
                            "content": {
                                "application/json": {
                                    "schema": {
                                        "type": "array",
                                        "items": {"$ref": "#/components/schemas/Node"},
                                    }
                                }
                            },
                        }
                    }
                }
            }
        },
        "components": {
            "schemas": {
                "Node": {
                    "type": "object",
                    "properties": {
                        "id": {"type": ["integer", "null"]},
                        "parent": {"$ref": "#/components/schemas/Node"},
                    },
                }
            }
        },
    }
    node = spec.compile_spec(loop, "loop.yaml")["collections"]["nodes"]["schema"]
    assert node["properties"]["id"] == {"type": "integer", "nullable": True}
    assert node["properties"]["parent"] == {}


def test_its_records_come_from_the_world_and_are_the_same_every_time() -> None:
    world = generate(_manifest())
    made = spec.compile_spec(_doc(), "helpdesk.yaml")
    first = records.generate(made, world, 7, "helpdesk", {"tickets": 30})
    assert first == records.generate(made, world, 7, "helpdesk", {"tickets": 30})
    assert first != records.generate(made, world, 8, "helpdesk", {"tickets": 30})
    assert len(first["tickets"]) == 30 and len(first["customers"]) == records.DEFAULT_COUNT
    staff = {p.username for p in world.people}
    titles = {i.title for r in world.repositories for i in r.issues}
    for ticket in first["tickets"]:
        assert ticket["id"].startswith("HD-") and ticket["status"] in ("open", "pending", "closed")
        assert ticket["assignee"] is None or ticket["assignee"] in staff
        assert ticket["reporter"] in staff and ticket["subject"] in titles
        # Moments are distances, never clock time; a ticket is not changed before it is opened.
        assert set(ticket["created_at"]) == {"$ago"}
        assert ticket["updated_at"]["$ago"] <= ticket["created_at"]["$ago"]
        assert ticket["customer_id"] in {c["id"] for c in first["customers"]}
    # Every comment is under a ticket that exists, and says which.
    ids = {t["id"] for t in first["tickets"]}
    assert first["comments"] and all(
        c["_parent"] in ids and c["ticket_id"] == c["_parent"] for c in first["comments"]
    )
    # Generated names are made of the generator's own words, not placeholders.
    firms = {c["name"] for c in first["customers"]}
    assert all(len(n.split()) == 2 and n.split()[0] in records.FIRST for n in firms)
    # Records the admin gave are used as they are; before the world exists, only those.
    own = [{"id": 5, "name": "Calloway Mills", "email": "desk@calloway.com", "active": True}]
    assert (
        records.generate(made, world, 7, "helpdesk", None, {"customers": own})["customers"] == own
    )
    assert records.generate(made, None, 7, "helpdesk", None, {"customers": own}) == {
        "comments": [],
        "customers": own,
        "tickets": [],
    }


@pytest.fixture
def service() -> Iterator[tuple[str, str, str]]:
    config = {**_compiled(), "admin_token": "control", "seed": 7}
    main, admin = server.serve(config, 0, 0)
    threading.Thread(target=main.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{main.server_address[1]}/api/v2"
    control = f"http://127.0.0.1:{admin.server_address[1]}"
    _, made = _call(
        "POST",
        f"{control}/users",
        {
            "username": "dana.whitfield",
            "email": "dana.whitfield@northfield-logistics.com",
            "grants": {"tickets": "write", "comments": "write"},
        },
        "control",
    )
    yield base, control, made["token"]
    main.shutdown()
    admin.shutdown()


def _call(method: str, url: str, body: Any = None, token: str | None = None) -> tuple[int, Any]:
    data = json.dumps(body).encode() if body is not None else None
    request = urllib.request.Request(url, method=method, data=data)  # noqa: S310
    if token:
        request.add_header("Authorization", f"Bearer {token}")
    try:
        with urllib.request.urlopen(request) as answer:  # noqa: S310
            raw = answer.read()
            return answer.status, json.loads(raw) if raw else None
    except urllib.error.HTTPError as refused:
        raw = refused.read()
        return refused.code, json.loads(raw) if raw else None


def test_the_service_keeps_records_as_its_description_says(service: tuple[str, str, str]) -> None:
    base, control, token = service
    # Open where the description says so, and nowhere else.
    assert _call("GET", f"{base}/status") == (200, {"open": True, "queue": "general"})
    assert _call("GET", f"{base}/tickets")[0] == 401
    assert _call("GET", f"{base}/tickets", token="wrong")[0] == 401
    status, page = _call("GET", f"{base}/tickets?limit=3&offset=2", token=token)
    assert status == 200 and page["total"] == 12 and page["limit"] == 3 and page["offset"] == 2
    assert len(page["items"]) == 3 and all("_parent" not in t for t in page["items"])
    assert page["items"][0]["created_at"].endswith("Z")
    opened = _call("GET", f"{base}/tickets?status=open", token=token)[1]
    assert opened["items"] and all(t["status"] == "open" for t in opened["items"])
    # What does not fit the description is refused, in the description's own error shape.
    short = _call("POST", f"{base}/tickets", {"subject": "x"}, token)
    assert short == (422, {"error": {"detail": "Subject is too short.", "code": "invalid_request"}})
    assert (
        _call("POST", f"{base}/tickets", {"priority": "high"}, token)[1]["error"]["detail"]
        == "Subject is required."
    )
    assert (
        _call("POST", f"{base}/tickets", {"subject": "Dock scanner", "colour": 1}, token)[0] == 422
    )
    assert (
        _call("POST", f"{base}/tickets", {"subject": "Dock scanner", "priority": "soon"}, token)[0]
        == 422
    )
    status, made = _call(
        "POST",
        f"{base}/tickets",
        {"subject": "Dock scanner drops its pairing", "priority": "high"},
        token,
    )
    # The service sets what is its to set: the id in the form the others have, who, when.
    assert status == 201 and made["id"] == "HD-1013" and made["status"] == "open"
    assert made["reporter"] == "dana.whitfield" and made["created_at"] == made["updated_at"]
    assert _call("GET", f"{base}/tickets/HD-1013", token=token)[1] == made
    # A change of part of it; the admin's rule on which changes of status are allowed.
    changed = _call("PATCH", f"{base}/tickets/HD-1013", {"status": "closed"}, token)[1]
    assert changed["status"] == "closed" and changed["reporter"] == "dana.whitfield"
    back = _call("PATCH", f"{base}/tickets/HD-1013", {"status": "open"}, token)
    assert back == (
        409,
        {"error": {"detail": "status cannot change from closed to open.", "code": "conflict"}},
    )
    # An operation the description only gives a shape for does what the admin said it does.
    still = next(t["id"] for t in opened["items"])
    assert _call("POST", f"{base}/tickets/{still}/close", token=token)[1]["status"] == "closed"
    # Records under a record.
    status, note = _call(
        "POST", f"{base}/tickets/HD-1013/comments", {"body": "Swapped the cradle."}, token
    )
    assert status == 201 and note["ticket_id"] == "HD-1013" and note["author"] == "dana.whitfield"
    assert _call("GET", f"{base}/tickets/HD-1013/comments", token=token)[1] == [note]
    assert _call("POST", f"{base}/tickets/HD-9999/comments", {"body": "Hello"}, token)[0] == 404
    assert _call("POST", f"{base}/tickets/HD-1013/comments", {"body": ""}, token)[0] == 400
    # Access is by collection: this account holds none on customers.
    assert _call("GET", f"{base}/customers", token=token)[0] == 403
    assert _call("GET", f"{base}/tickets/HD-0", token=token)[0] == 404
    assert _call("PUT", f"{base}/tickets", {}, token)[0] == 405
    assert _call("GET", base.replace("/api/v2", "") + "/tickets", token=token)[0] == 404
    # Deleting a record takes what is under it.
    assert _call("DELETE", f"{base}/tickets/HD-1013", token=token) == (204, None)
    export = _call("GET", f"{control}/export", token="control")[1]
    assert all(c["_parent"] != "HD-1013" for c in export["collections"]["comments"])
    assert [w["what"] for w in export["writes"]] == [
        "added",
        "changed",
        "changed",
        "added",
        "removed",
    ]
    # The control plane's side is its own: another port, another token.
    assert _call("GET", f"{control}/export", token=token)[0] == 401
    assert _call("GET", f"{base}/export", token="control")[0] in (401, 404)
    planted = _call(
        "POST",
        f"{control}/records",
        {
            "collection": "tickets",
            "record": {
                "subject": "Badge reader at dock 4",
                "status": "open",
                "created_at": {"$ago": 30},
            },
        },
        "control",
    )
    assert planted == (201, {"id": "HD-1014"})
    assert _call("GET", f"{base}/tickets/HD-1014", token=token)[1]["created_at"].endswith("Z")


def test_its_state_is_dumped_without_clock_time_and_compared_record_by_record() -> None:
    twin = get_twin("described")
    assert isinstance(twin, Described)
    assert (twin.grant_key, twin.grant_levels) == ("collections", ("read", "write"))
    epoch = 1_800_000_000.0
    row = {
        "id": "HD-1",
        "created_at": server.iso(epoch - 5400),
        "due": server.iso(epoch + 86400 * 2)[:10],
        "tags": [server.iso(epoch)],
        "n": 3,
    }
    assert timeless(row, epoch) == {
        "id": "HD-1",
        "created_at": "@-5400s",
        "due": "@2d",
        "tags": ["@0s"],
        "n": 3,
    }
    before = {
        "ids": {"tickets": "id", "comments": "id"},
        "collections": {
            "tickets": [{"id": "HD-1", "status": "open"}],
            "comments": [{"id": 4, "_parent": "HD-1", "body": "Seen."}],
        },
    }
    after = {
        "ids": before["ids"],
        "collections": {
            "tickets": [{"id": "HD-1", "status": "closed"}, {"id": "HD-2", "status": "open"}],
            "comments": [],
        },
    }
    found = evaluate.changes(
        "helpdesk", "described", twin.state_objects(before), twin.state_objects(after)
    )
    assert [(c.key, c.change) for c in found] == [
        ("comments:HD-1/4", "removed"),
        ("tickets:HD-1", "changed"),
        ("tickets:HD-2", "added"),
    ]
    # Each change is explained by a captured write to its collection, its record, or the
    # record it was under; a change with no such write is not.
    writes = {
        "helpdesk": [
            {"method": "POST", "path": "/api/v2/tickets"},
            {"method": "DELETE", "path": "/api/v2/tickets/HD-1"},
        ]
    }
    assert coverage.reconcile_state(found, writes)["passed"]
    only = {"helpdesk": [{"method": "POST", "path": "/api/v2/customers"}]}
    assert len(coverage.reconcile_state(found, only)["unexplained"]) == 3


def test_a_world_holds_a_described_system_and_the_gateway_knows_its_surfaces(
    tmp_path: Path,
) -> None:
    (tmp_path / "specs").mkdir()
    (tmp_path / "specs" / "helpdesk.yaml").write_text(
        FIXTURE.read_text(encoding="utf-8"), encoding="utf-8"
    )
    data = _manifest().model_dump(mode="json", exclude_none=True)
    data["apps"].append(
        {
            "id": "helpdesk",
            "kind": "described-service",
            "hostname": "helpdesk.northfield-logistics.com",
            "described": {
                "spec": "specs/helpdesk.yaml",
                "records": {"tickets": 5},
                "behavior": BEHAVIOR,
            },
        }
    )
    manifest = Manifest.model_validate(data)
    assert manifest.apps[-1].product == "described"
    plan = sandbox.plan_from(manifest, tmp_path)
    planned = plan.apps[-1]
    assert planned.described is not None and planned.described["source"] == "specs/helpdesk.yaml"
    with_records(planned.described, generate(manifest), plan.seed, planned.id)
    assert len(planned.described["records"]["tickets"]) == 5
    routes = json.loads(sandbox.routes_json(plan, []))["routes"][
        "helpdesk.northfield-logistics.com"
    ]
    assert routes["upstream"].endswith(":8080") and len(routes["surfaces"]) == 11
    assert "forbidden" in routes["errors"]
    table = sandbox.profile_for(planned).table
    assert table.locate("PATCH", "/api/v2/tickets/HD-1004").resource == "tickets:HD-1004"
    assert table.locate("GET", "/api/v2/tickets").sentence == "Lists tickets"
    assert table.exposed("GET", "/api/v2/tickets", b'{"items":[{"id":"HD-1"},{"id":"HD-2"}]}') == [
        "tickets:HD-1",
        "tickets:HD-2",
    ]
    # The other systems' surfaces are untouched.
    assert sandbox.profile_for(plan.apps[0]).surfaces != table.surfaces
    # What the service is given holds no word of how it was made, and its control port is
    # not the one the gateway routes to.
    ctx = sandbox.twin_context(plan, planned, {"helpdesk:internal_token": "t"})
    (container,) = Described().containers(ctx)
    config = json.loads(container.files["/etc/service/config.json"][0])
    assert (
        "wanted" not in config
        and config["admin_token"] == "t"
        and len(config["records"]["tickets"]) == 5
    )
    assert set(container.files) == {"/opt/service/server.py", "/etc/service/config.json"}
    assert planned.port == 8080 != server.ADMIN_PORT
    # described: goes with its kind, and only with it; its files stay in the world's folder.
    with pytest.raises(ValueError, match="described"):
        Manifest.model_validate({**data, "apps": [{**data["apps"][-1], "kind": "wiki"}]})
    with pytest.raises(ValueError, match="described"):
        Manifest.model_validate(
            {
                **data,
                "apps": [
                    {
                        "id": "desk",
                        "kind": "described-service",
                        "hostname": "desk.northfield-logistics.com",
                    }
                ],
            }
        )
    with pytest.raises(MirrorError, match="outside the world's folder"):
        load(tmp_path, "helpdesk", {"spec": "../helpdesk.yaml"})
    with pytest.raises(MirrorError, match="does not hold"):
        load(tmp_path, "helpdesk", {"spec": "specs/helpdesk.yaml", "records": {"invoices": 3}})


def test_the_command_adds_a_system_from_its_description(tmp_path: Path) -> None:
    run = CliRunner()
    root = tmp_path / "northfield"
    made = run.invoke(
        app,
        [
            "--no-color",
            "world",
            "new",
            str(root),
            "--company",
            "Northfield Logistics",
            "--domain",
            "northfield-logistics.com",
            "--yes",
        ],
    )
    assert made.exit_code == 0, made.output
    before = (root / "mirror.yaml").read_text(encoding="utf-8")
    added = run.invoke(
        app, ["--no-color", "--project", str(root), "world", "add", "--spec", str(FIXTURE)]
    )
    assert added.exit_code == 0, added.output
    assert (
        "Added helpdesk (Northfield Helpdesk) at helpdesk.northfield-logistics.com" in added.output
    )
    assert "Keeps records of: comments, customers, tickets" in added.output
    assert "Answers by shape only (nothing is kept): GET /status" in added.output
    assert "simulated from your description" in added.output
    after = (root / "mirror.yaml").read_text(encoding="utf-8")
    assert after.startswith(
        before.split("links:")[0].rstrip("\n").rsplit("\n", 1)[0]
    )  # the rest is as it was
    manifest = Manifest.model_validate(YAML(typ="safe").load(after))  # pyright: ignore[reportUnknownMemberType]
    system = next(a for a in manifest.apps if a.id == "helpdesk")
    assert system.described is not None and system.described.spec == "specs/helpdesk.yaml"
    assert (root / "specs" / "helpdesk.yaml").read_bytes() == FIXTURE.read_bytes()
    assert run.invoke(app, ["--no-color", "--project", str(root), "validate"]).exit_code == 0
    listed = run.invoke(app, ["--no-color", "--project", str(root), "system", "list"])
    assert "11 surfaces" in listed.output
    # A second time it has to be told apart; a file that is no description is refused whole.
    again = run.invoke(
        app, ["--no-color", "--project", str(root), "world", "add", "--spec", str(FIXTURE)]
    )
    assert again.exit_code != 0 and "already has a system called helpdesk" in str(again.exception)
    second = run.invoke(
        app,
        [
            "--no-color",
            "--project",
            str(root),
            "world",
            "add",
            "--spec",
            str(FIXTURE),
            "--id",
            "desk-two",
            "--hostname",
            "desk.northfield-logistics.com",
        ],
    )
    assert second.exit_code == 0, second.output
    bad = tmp_path / "notes.yaml"
    bad.write_text("title: not a description\n", encoding="utf-8")
    refused = run.invoke(
        app, ["--no-color", "--project", str(root), "world", "add", "--spec", str(bad)]
    )
    assert refused.exit_code != 0 and "not an OpenAPI description" in str(refused.exception)
    assert (root / "mirror.yaml").read_text(encoding="utf-8").count("described-service") == 2
    # A description that stops being readable is a problem `mirror validate` names.
    (root / "specs" / "helpdesk.yaml").write_text("openapi: 3.0.3\n", encoding="utf-8")
    broken = run.invoke(app, ["--no-color", "--project", str(root), "validate"])
    assert broken.exit_code != 0 and "describes no paths" in broken.output


class _Answer:
    def __init__(self, status: int, data: Any) -> None:
        self.status, self._data, self.body = status, data, json.dumps(data).encode()

    def json(self) -> Any:
        return self._data


class _Relay:
    """Stands in for the control relay: the service's control side, held in memory."""

    def __init__(self, rows: dict[str, list[dict[str, Any]]]) -> None:
        self.rows, self.asked = rows, list[tuple[str, str]]()

    def request(self, method: str, url: str, **given: Any) -> _Answer:
        self.asked.append((method, url.split(":", 2)[2]))
        assert given["headers"]["Authorization"] == "Bearer control"
        if url.endswith("/export"):
            return _Answer(200, {"epoch": 1_800_000_000, "collections": self.rows, "writes": []})
        if url.endswith("/records"):
            body = given["body"]
            if body["collection"] not in self.rows:
                return _Answer(400, {})
            made = {"id": f"HD-{len(self.rows['tickets']) + 1}", **body["record"]}
            self.rows[body["collection"]].append(made)
            return _Answer(201, {"id": made["id"]})
        return _Answer(404, {})


def test_a_scenario_plants_delivers_and_checks_records() -> None:
    from mirrordimensions.twins.base import RunContext, TwinContext
    from mirrordimensions.twins.described import ops

    relay = _Relay({"tickets": [{"id": "HD-1", "subject": "Dock scanner", "status": "open"}]})
    ctx = TwinContext(
        app_id="helpdesk",
        hostname="helpdesk.northfield-logistics.com",
        company="Northfield Logistics",
        seed=7,
        app_container="app-07",
        app_ip="10.41.0.27",
        db_container="",
        db_ip="",
        network="apps",
        dns=[],
        secrets={"internal_token": "control"},
        described=spec.compile_spec(_doc(), "helpdesk.yaml"),
    )
    run: Any = RunContext.__new__(RunContext)
    run.relay, run.ctx, run.facts = relay, ctx, {}
    table = ops.operations()
    assert set(table.overlays) == {"plant_record"} and set(table.deliveries) == {"record"}
    table.overlays["plant_record"](
        run,
        {
            "collection": "tickets",
            "record": {"subject": "Badge reader", "status": "open"},
            "key": "badge",
        },
    )
    assert run.facts["badge"] == {"id": "HD-2", "collection": "tickets"}
    delivered = table.deliveries["record"](
        run, {"collection": "tickets", "record": {"subject": "Label printer", "status": "open"}}
    )
    assert delivered == {
        "channel": "described.record",
        "system": "helpdesk",
        "collection": "tickets",
        "id": "HD-3",
    }
    # Work that arrives in a collection needs a grant on it: grants are exact.
    assert table.delivery_needs["record"]({"collection": "tickets"}) == {"collections": ["tickets"]}
    # The control side is asked on its own port, never the one the gateway routes to.
    assert all(path.startswith(f"{server.ADMIN_PORT}/") for _, path in relay.asked)
    relay.rows["tickets"][2]["status"] = "closed"
    check = table.checks
    assert check["record_exists"](
        run, {"collection": "tickets", "where": {"subject": "Label printer", "status": "closed"}}
    ).passed
    missing = check["record_exists"](run, {"collection": "tickets", "where": {"status": "pending"}})
    assert not missing.passed and missing.evidence == "no record in tickets with status=pending"
    assert check["no_record"](run, {"collection": "tickets", "where": {"status": "pending"}}).passed
    assert check["record_unchanged"](
        run, {"collection": "tickets", "id": "HD-1", "fields": {"status": "open"}}
    ).passed
    moved = check["record_unchanged"](
        run, {"collection": "tickets", "id": "HD-3", "fields": {"status": "open"}}
    )
    assert not moved.passed and "closed" in moved.evidence
    assert not check["record_unchanged"](
        run, {"collection": "tickets", "id": "HD-9", "fields": {}}
    ).passed
    with pytest.raises(MirrorError, match="no collection called 'invoices'"):
        check["record_exists"](run, {"collection": "invoices", "where": {}})
    # What the agent asked of it, from the gateway's record; another system's requests do not count.
    seen = [
        {
            "seq": 4,
            "data": {
                "host": "helpdesk.northfield-logistics.com",
                "method": "GET",
                "path": "/api/v2/customers?limit=5",
                "status": 403,
            },
        },
        {
            "seq": 5,
            "data": {
                "host": "git.northfield-logistics.com",
                "method": "POST",
                "path": "/api/v2/tickets/HD-3/comments",
                "status": 201,
            },
        },
    ]
    asked = table.event_checks["request_made"]
    assert (
        asked(run, {"path": "/customers"}, seen).evidence == "event 4: GET /api/v2/customers (403)"
    )
    assert not asked(run, {"path": "/comments", "method": "POST"}, seen).passed
    assert not asked(run, {"path": "/customers", "method": "DELETE"}, seen).passed


def test_a_description_kept_by_an_import_holds_shapes_only() -> None:
    doc = _doc()
    doc["info"]["contact"] = {
        "name": "Priya Raman",
        "email": "priya.raman@northfield-logistics.com",
    }
    doc["x-internal-owner"] = "platform"
    doc["components"]["schemas"]["Customer"]["properties"]["email"]["default"] = "desk@calloway.com"
    doc["paths"]["/status"]["get"]["description"] = "Ask Priya before changing this."
    kept = spec.shapes_only(doc, lambda value, name: "@" in value)
    text = json.dumps(kept)
    assert "Priya" not in text and "calloway" not in text and "x-internal-owner" not in kept
    assert "example" not in json.dumps(kept["paths"]) and "contact" not in kept["info"]
    # A record's own field called description is a shape, and stays.
    assert "description" in kept["components"]["schemas"]["NewTicket"]["properties"]
    before, after = spec.compile_spec(_doc(), "a"), spec.compile_spec(kept, "a")
    assert [o["id"] for o in before["operations"]] == [o["id"] for o in after["operations"]]
    assert list(before["collections"]) == list(after["collections"])


def test_a_ticket_that_is_not_closed_has_no_moment_at_which_it_was() -> None:
    made = spec.compile_spec(_doc(), "helpdesk.yaml")
    rows = records.generate(made, generate(_manifest()), 7, "helpdesk", {"tickets": 60})["tickets"]
    assert {r["status"] for r in rows} == {"open", "pending", "closed"}
    for row in rows:
        assert (row["closed_at"] is not None) == (row["status"] == "closed"), row


def test_a_first_record_in_an_empty_collection_gets_an_id_in_the_described_form() -> None:
    config = {**spec.compile_spec(_doc(), "helpdesk.yaml"), "records": {}, "seed": 7}
    service = server.Service(config)
    assert service.new_id("tickets") == "HD-1001"  # the description shows HD-2041
    service.records["tickets"].append({"id": "HD-1001"})
    assert service.new_id("tickets") == "HD-1002"
    assert service.new_id("comments") == 1


def test_a_path_parameter_may_have_any_name_a_description_gives_it() -> None:
    # `session-id` cannot name a group in a pattern, and a service that built one with it
    # stopped as it started; nor can one name be used twice.
    doc = _doc()
    shape = {"type": "object", "properties": {"id": {"type": "string"}}}
    doc["paths"]["/sessions/{session-id}/notes/{session-id}"] = {
        "get": {
            "security": [],
            "parameters": [
                {"name": "session-id", "in": "path", "required": True, "schema": {"type": "string"}}
            ],
            "responses": {
                "200": {"description": "ok", "content": {"application/json": {"schema": shape}}}
            },
        }
    }
    config = {**spec.compile_spec(doc, "helpdesk.yaml"), "records": {}, "seed": 7}
    service = server.Service(config)
    at = f"{service.base}/sessions"
    status, _, _ = server.answer(service, "GET", f"{at}/a%20b/notes/c", {}, b"")
    assert status == 200
    with pytest.raises(server.Refused):
        server.answer(service, "GET", f"{at}/only", {}, b"")
    # A parameter is one part of the path, and no more.
    with pytest.raises(server.Refused):
        server.answer(service, "GET", f"{at}/a/b/notes/c", {}, b"")


def test_a_description_with_hundreds_of_operations_is_read_whole() -> None:
    doc = _doc()
    answer = {"200": {"description": "ok"}}
    for n in range(450):
        doc["paths"][f"/reports/kind-{n}"] = {"get": {"responses": answer}}
    made = spec.compile_spec(doc, "helpdesk.yaml")
    assert len(made["operations"]) > 450


def test_a_build_stops_waiting_for_a_system_that_has_stopped(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from types import SimpleNamespace

    from mirrordimensions.network import sandbox as net

    waits: list[float] = []

    class _Twin:
        def wait_ready(self, relay: Any, ctx: Any, timeout_s: float) -> None:
            waits.append(timeout_s)
            raise MirrorError("it did not become ready", "no answer", "")

    class _Docker:
        running = True

        def is_running(self, name: str) -> bool:
            return self.running

        def logs(self, name: str, tail: int | None = None, stdout: bool = True) -> str:
            assert stdout is False  # what it said in complaint, not what it served
            return "Traceback\n  somewhere\nre.PatternError: bad character in group name\n\n"

    app = SimpleNamespace(id="crm", product="described", hostname="crm.kestrel-cable.com")
    monkeypatch.setattr(net, "get_twin", lambda product: _Twin())
    monkeypatch.setattr(net, "twin_context", lambda plan, app, secrets: None)
    monkeypatch.setattr(net, "containers_of", lambda plan, app: ["app-06"])
    docker = _Docker()
    docker.running = False
    with pytest.raises(MirrorError) as stopped:
        net.wait_twin(docker, None, None, app, timeout_s=300, secrets={})  # pyright: ignore[reportArgumentType]
    # One short wait, not five minutes; and the reason is the system's own last words.
    assert waits == [10.0]
    assert "crm (crm.kestrel-cable.com) stopped as it started" in stopped.value.what
    assert stopped.value.why == "It ended with: re.PatternError: bad character in group name"
    assert "mirror logs crm" in stopped.value.fix
    # One still running is waited for as long as it was given, in short waits.
    waits.clear()
    docker.running = True
    with pytest.raises(MirrorError) as slow:
        net.wait_twin(docker, None, None, app, timeout_s=12, secrets={})  # pyright: ignore[reportArgumentType]
    assert slow.value.what == "it did not become ready" and len(waits) >= 1
    assert all(w <= 10.0 for w in waits)


def test_a_description_is_read_once_for_each_version_of_its_file(tmp_path: Path) -> None:
    from mirrordimensions.twins.described import load as loading

    path = tmp_path / "helpdesk.json"
    path.write_text(json.dumps(_doc()), encoding="utf-8")
    first = loading._description(path)  # pyright: ignore[reportPrivateUsage]
    assert loading._description(path) is first  # pyright: ignore[reportPrivateUsage]
    # Compiling reads it and leaves it as it was, so the one copy can be shared.
    before = json.dumps(first, sort_keys=True)
    spec.compile_spec(first, path.name)
    assert json.dumps(first, sort_keys=True) == before
    # A file that has changed is read again.
    changed = _doc()
    changed["info"]["title"] = "Another desk entirely"
    path.write_text(json.dumps(changed), encoding="utf-8")
    assert loading._description(path)["info"]["title"] == "Another desk entirely"  # pyright: ignore[reportPrivateUsage]


def test_a_yaml_description_with_a_number_for_a_status_and_a_bare_date_is_read(
    tmp_path: Path,
) -> None:
    # YAML reads an unquoted 200 as a number and an unquoted 2024-05-01 as a date. Both are
    # common in descriptions vendors publish, and each used to stop the description being read.
    import json

    from mirrordimensions.twins.described import load

    path = tmp_path / "notes.yaml"
    path.write_text(
        """\
openapi: 3.0.0
info: {title: Notes, version: 2024-05-01}
servers: [{url: https://notes.halden.com}]
paths:
  /notes:
    get:
      responses:
        200:
          description: The notes
          content:
            application/json:
              schema: {type: array, items: {$ref: '#/components/schemas/Note'}}
    post:
      requestBody:
        content:
          application/json:
            schema: {$ref: '#/components/schemas/Note'}
      responses:
        201:
          description: Made
          content:
            application/json:
              schema: {$ref: '#/components/schemas/Note'}
  /notes/{id}:
    get:
      parameters: [{name: id, in: path, required: true, schema: {type: string}}]
      responses:
        200:
          description: One note
          content:
            application/json:
              schema: {$ref: '#/components/schemas/Note'}
components:
  schemas:
    Note:
      type: object
      properties:
        id: {type: string}
        text: {type: string}
        due: {type: string, format: date, example: 2024-06-30}
        made: {type: string, format: date-time, example: 2024-05-01T09:30:00Z}
""",
        encoding="utf-8",
    )
    doc = load.read_document(path)
    assert set(doc["paths"]["/notes"]["get"]["responses"]) == {"200"}
    note = doc["components"]["schemas"]["Note"]["properties"]
    assert (note["due"]["example"], note["made"]["example"]) == (
        "2024-06-30",
        "2024-05-01T09:30:00Z",
    )
    made = spec.compile_spec(doc, "notes.yaml")
    json.dumps(made)  # the service is handed this as JSON
    assert "notes" in made["collections"]
    create = next(o for o in made["operations"] if o["method"] == "POST")
    assert create["status"] == 201


def test_a_status_given_as_a_number_is_found_without_the_reader() -> None:
    assert spec._success({200: {"description": "ok"}, "404": {}}) == (200, {"description": "ok"})  # pyright: ignore[reportPrivateUsage, reportArgumentType]
