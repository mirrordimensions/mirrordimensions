# SPDX-License-Identifier: Apache-2.0
"""A described system from the inside (decision 0034): its groups and operations as a
person reads them, an answer the admin fixes for an operation, the examples kept from a
description, and the operations a run used."""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any

import pytest
from ruamel.yaml import YAML

from mirrordimensions.errors import MirrorError
from mirrordimensions.service import described, init_project, load_project, worlddef
from mirrordimensions.twins.described import inside, server, spec

FIXTURE = Path(__file__).resolve().parent.parent / "fixtures" / "described" / "helpdesk.yaml"


def _doc() -> Any:
    return YAML(typ="safe").load(FIXTURE.read_text(encoding="utf-8"))  # pyright: ignore[reportUnknownMemberType]


def _reason(value: str, name: str) -> str:
    return "It looks like a person's details" if "@" in value or name == "email" else ""


def test_a_description_is_shown_as_groups_of_records_and_operations_that_keep_nothing() -> None:
    doc = _doc()
    seen = inside.overview(doc, spec.compile_spec(doc, "helpdesk.yaml"))
    groups = {g["name"]: g for g in seen["groups"]}
    assert set(groups) == {"tickets", "comments", "customers"}
    # A group under one record of another is drawn inside it.
    assert groups["comments"]["parent"] == "tickets" and groups["tickets"]["parent"] == ""
    assert groups["tickets"]["records"] == 12 and "POST" in groups["tickets"]["methods"]
    assert [p["prefix"] for p in seen["paths"]] == ["/status"]
    status = next(o for o in seen["operations"] if o["id"] == "serviceStatus")
    assert not status["keeps"] and status["answer"] == "shape" and status["behaviour"] == ""
    counts = seen["counts"]
    assert counts["operations"] == len(seen["operations"]) == counts["keeps"] + counts["shape_only"]
    assert counts["groups"] == 3 and counts["examples"] > 0


def test_an_operation_says_what_it_takes_and_what_it_gives_back() -> None:
    doc = _doc()
    compiled = spec.compile_spec(doc, "helpdesk.yaml")
    made = inside.detail(doc, compiled, "createTicket")
    assert made is not None and made["checks"] and made["answer"] == "record"
    fields = {f["name"]: f for f in made["fields"]}
    assert fields["subject"]["required"] and fields["subject"]["kind"] == "Text"
    assert json.loads(made["request_sample"])  # a body that could be sent
    status = inside.detail(doc, compiled, "serviceStatus")
    assert status is not None and status["answer"] == "shape" and status["status"] == 200
    assert json.loads(status["sample"])["queue"] == "general"  # the description's own example
    assert inside.detail(doc, compiled, "noSuchOperation") is None


def test_an_operation_that_asks_for_an_upload_or_a_stream_is_marked() -> None:
    doc = _doc()
    doc["paths"]["/tickets/{id}/attachments"] = {
        "post": {
            "operationId": "attach",
            "requestBody": {"content": {"multipart/form-data": {"schema": {"type": "object"}}}},
            "responses": {"201": {"description": "Attached"}},
        }
    }
    doc["paths"]["/events"] = {
        "get": {
            "operationId": "events",
            "responses": {
                "200": {"content": {"text/event-stream": {"schema": {"type": "string"}}}}
            },
        }
    }
    seen = inside.overview(doc, spec.compile_spec(doc, "helpdesk.yaml"))
    marked = {o["id"]: o["limit"] for o in seen["operations"] if o["limit"]}
    assert marked == {"attach": "upload", "events": "stream"}
    assert seen["counts"]["unsupported"] == 2


def test_an_operation_that_keeps_nothing_can_be_given_its_answer() -> None:
    compiled = spec.compile_spec(_doc(), "helpdesk.yaml")
    spec.apply_behavior(
        compiled,
        [{"on": "serviceStatus", "answer": {"open": False, "queue": "night"}, "status": 503}],
        "helpdesk",
    )
    compiled["records"] = {}
    service = server.Service({**compiled, "admin_token": "control", "seed": 7})
    status, body, _ = server.answer(service, "GET", "/api/v2/status", {}, b"")
    assert (status, body) == (503, {"open": False, "queue": "night"})
    doc = _doc()
    shown = inside.detail(doc, compiled, "serviceStatus")
    assert shown is not None and shown["answer"] == "fixed" and shown["status"] == 503
    assert inside.overview(doc, compiled)["counts"]["behaviours"] == 1

    # An answer is for an operation that keeps nothing; fields are for one on a record.
    fresh = spec.compile_spec(_doc(), "helpdesk.yaml")
    with pytest.raises(MirrorError, match="acts on a record"):
        spec.apply_behavior(fresh, [{"on": "closeTicket", "answer": {}}], "helpdesk")
    with pytest.raises(MirrorError, match="acts on no record"):
        spec.apply_behavior(fresh, [{"on": "serviceStatus", "set": {"open": True}}], "helpdesk")
    with pytest.raises(MirrorError, match="status 99"):
        spec.apply_behavior(fresh, [{"on": "serviceStatus", "answer": {}, "status": 99}], "h")


def test_examples_are_kept_except_those_that_look_like_a_secret_or_a_person() -> None:
    doc = _doc()
    doc["info"]["contact"] = {"name": "Priya Raman"}
    doc["paths"]["/status"]["get"]["responses"]["200"]["content"]["application/json"]["example"] = {
        "open": True,
        "queue": "returns",
    }
    doc["components"]["schemas"]["Customer"]["properties"]["email"]["example"] = "desk@calloway.com"
    before = copy.deepcopy(doc)
    kept, found = inside.with_examples(doc, None, _reason)
    assert doc == before  # the description read is not changed
    text = json.dumps(kept)
    assert "calloway" not in text and "contact" not in kept["info"]
    left = [f for f in found if f["left_out"]]
    assert len(left) == 1 and left[0]["value"] == "" and "email" in left[0]["left_out"]
    assert any(f["where"].startswith("GET /status: the answer 200") for f in found)
    # What is kept compiles to the same service, and answers with the example given.
    compiled = spec.compile_spec(kept, "helpdesk.yaml")
    assert [o["id"] for o in compiled["operations"]] == [
        o["id"] for o in spec.compile_spec(_doc(), "helpdesk.yaml")["operations"]
    ]
    status = next(o for o in compiled["operations"] if o["id"] == "serviceStatus")
    assert status["response"]["example"] == {"open": True, "queue": "returns"}
    # With no one asked, an import keeps none, as before.
    assert "example" not in json.dumps(spec.shapes_only(_doc())["paths"])


@pytest.fixture
def root(tmp_path: Path) -> Path:
    made = tmp_path / "northfield-ops"
    init_project(made, seed=48213)
    worlddef.add_described(load_project(made), FIXTURE, "helpdesk")
    return made


def _said(root: Path) -> dict[str, Any]:
    data = YAML(typ="safe").load((root / "mirror.yaml").read_text("utf-8"))  # pyright: ignore[reportUnknownMemberType]
    return next(a for a in data["apps"] if a["id"] == "helpdesk")["described"]


def test_what_an_operation_does_is_written_to_the_worlds_definition(root: Path) -> None:
    project = load_project(root)
    assert described.inside(project, "helpdesk").counts["behaviours"] == 0
    change = described.set_behaviour(
        project, "helpdesk", "serviceStatus", {"answer": {"open": False, "queue": "night"}}
    )
    assert change.applies == "rebuild" and "serviceStatus" in change.what
    assert _said(root)["behavior"] == [
        {"on": "serviceStatus", "answer": {"open": False, "queue": "night"}}
    ]
    assert described.operation(project, "helpdesk", "serviceStatus").answer == "fixed"
    # Saying it again replaces what was said, however the operation was named.
    described.set_behaviour(project, "helpdesk", "closeTicket", {"set": {"status": "closed"}})
    described.set_behaviour(project, "helpdesk", "serviceStatus", {"answer": {"open": True}})
    assert [b["on"] for b in _said(root)["behavior"]] == ["closeTicket", "serviceStatus"]
    # What the description cannot carry is refused, and nothing is written.
    before = (root / "mirror.yaml").read_text("utf-8")
    with pytest.raises(MirrorError, match="acts on a record"):
        described.set_behaviour(project, "helpdesk", "closeTicket", {"answer": {"ok": True}})
    with pytest.raises(MirrorError, match="Nothing was said"):
        described.set_behaviour(project, "helpdesk", "serviceStatus", {})
    assert (root / "mirror.yaml").read_text("utf-8") == before
    described.remove_behaviour(project, "helpdesk", "serviceStatus")
    described.remove_behaviour(project, "helpdesk", "closeTicket")
    assert "behavior" not in _said(root)
    with pytest.raises(MirrorError, match="beyond its shape"):
        described.remove_behaviour(project, "helpdesk", "serviceStatus")
    with pytest.raises(MirrorError, match="not built from a description"):
        described.inside(project, "code")


def test_examples_are_reviewed_and_then_kept_in_a_file_of_their_own(root: Path) -> None:
    project = load_project(root)
    source = root.parent / "helpdesk-given.yaml"
    doc = _doc()
    doc["components"]["schemas"]["Customer"]["properties"]["email"]["example"] = "desk@calloway.com"
    YAML().dump(doc, source)  # pyright: ignore[reportUnknownMemberType]
    before = (root / "mirror.yaml").read_text("utf-8")
    review = described.keep_examples(project, "helpdesk", source)
    assert review.kept > 0 and review.left_out == 1 and review.spec == ""
    assert review.operations == review.operations_now
    assert (root / "mirror.yaml").read_text("utf-8") == before  # a review changes nothing
    kept = described.keep_examples(project, "helpdesk", source, write=True)
    assert kept.spec == "specs/helpdesk-with-examples.yaml" and kept.change is not None
    assert kept.change.applies == "rebuild" and _said(root)["spec"] == kept.spec
    text = (root / kept.spec).read_text("utf-8")
    assert "calloway" not in text and "example: general" in text
    assert described.inside(load_project(root), "helpdesk").counts["examples"] == kept.kept
    with pytest.raises(MirrorError, match="There is no file"):
        described.keep_examples(project, "helpdesk", root / "gone.yaml")


def test_the_operations_a_run_used_are_counted(root: Path) -> None:
    project = load_project(root)
    host = described.inside(project, "helpdesk").hostname
    run = root / ".mirror" / "runs" / "r_used0001"
    run.mkdir(parents=True)

    def event(seq: int, kind: str, **data: Any) -> str:
        return json.dumps(
            {
                "seq": seq,
                "ts": f"2026-11-24T10:00:{seq:02d}.000Z",
                "run_id": run.name,
                "source": "gateway",
                "type": kind,
                "data": data,
            }
        )

    lines = [
        event(1, "http.exchange", host=host, where={"surface": "listTickets"}),
        event(2, "http.exchange", host=f"{host}:443", where={"surface": "listTickets"}),
        event(3, "http.exchange", host=host, where={"surface": "closeTicket"}),
        event(4, "http.exchange", host="git.elsewhere.com", where={"surface": "listTickets"}),
        event(5, "http.exchange", host=host, where={}),
    ]
    (run / "events.jsonl").write_text("\n".join(lines) + "\n", encoding="utf-8")
    used = described.used_in_run(project, "helpdesk", run.name)
    assert used.requests == 3 and used.operations == {"listTickets": 2, "closeTicket": 1}


def test_the_commands_print_a_system_from_the_inside_and_its_examples(root: Path) -> None:
    from typer.testing import CliRunner

    from mirrordimensions.cli.app import app

    run = CliRunner()
    base = ["--no-color", "--project", str(root), "system"]
    seen = run.invoke(app, [*base, "inside", "helpdesk"])
    assert seen.exit_code == 0, seen.output
    assert "3 group(s) of records" in seen.output and "inside each of tickets" in seen.output
    one = run.invoke(app, [*base, "inside", "helpdesk", "--operation", "serviceStatus"])
    assert one.exit_code == 0 and "a value of the declared shape" in one.output
    listed = run.invoke(app, [*base, "examples", "helpdesk", "--from", str(FIXTURE)])
    assert listed.exit_code == 0, listed.output
    assert "would be kept" in listed.output and "--keep" in listed.output
    kept = run.invoke(app, [*base, "examples", "helpdesk", "--from", str(FIXTURE), "--keep"])
    assert kept.exit_code == 0 and "specs/helpdesk-with-examples.yaml" in kept.output
    # With no file named and none recorded by an import, it says what to give.
    lost = run.invoke(app, [*base, "examples", "helpdesk"])
    assert isinstance(lost.exception, MirrorError)
    assert "Give the description again" in lost.exception.fix
