# SPDX-License-Identifier: Apache-2.0
"""A described system from the inside (decision 0034): what its description became, what
one operation takes and gives back, what an operation is told to do beyond its shape, the
examples kept from a description, and which operations a run used."""

from __future__ import annotations

from io import StringIO
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field
from ruamel.yaml import YAML

from mirrordimensions.config.manifest import App, Behavior, Described
from mirrordimensions.errors import MirrorError
from mirrordimensions.hostos.files import make_dir, write_text
from mirrordimensions.project import Project
from mirrordimensions.service.changes import Change
from mirrordimensions.service.systems import _app, _manifest, edit_manifest  # pyright: ignore[reportPrivateUsage]
from mirrordimensions.twins.base import (
    check_behavior,
    compile_description,
    described_document,
    described_operation,
    described_overview,
    description_with_examples,
    load_described,
    read_description,
)

SHOWN = 200  # examples listed for review, of each kind


class OperationLine(BaseModel):
    id: str
    method: str
    path: str
    role: str
    group: str = Field(description="The group of records it acts on, or its path group")
    keeps: bool = Field(description="Whether it acts on records the service keeps")
    checks: bool = Field(description="Whether a request is checked against a declared shape")
    answer: str = Field(description="fixed, record, list, shape or empty")
    limit: str = Field(description="upload or stream: described, and not done by the service")
    behaviour: str = Field(description="record or answer, when mirror.yaml says what it does")


class Refers(BaseModel):
    field: str
    group: str


class Group(BaseModel):
    name: str
    path: str
    parent: str
    operations: int
    methods: list[str]
    records: int
    fields: int
    refers: list[Refers]


class PathGroup(BaseModel):
    prefix: str
    operations: int
    checks: int
    empty: int


class Inside(BaseModel):
    """What a description became: every operation, in the groups a person reads them by."""

    id: str
    hostname: str
    title: str
    spec: str
    counts: dict[str, int]
    groups: list[Group]
    paths: list[PathGroup]
    operations: list[OperationLine]


class FieldRow(BaseModel):
    name: str
    depth: int
    kind: str
    required: bool
    rule: str


class BehaviourNow(BaseModel):
    set: dict[str, Any]
    transitions: dict[str, dict[str, list[str]]]
    answer: str | None
    status: int | None


class Operation(BaseModel):
    id: str
    method: str
    path: str
    sentence: str
    role: str
    group: str
    keeps: bool
    checks: bool
    fields: list[FieldRow]
    request_sample: str
    query: list[str]
    answer: str
    status: int
    refuses_with: int
    sample: str
    has_example: bool
    limit: str
    behaviour: BehaviourNow


class ExampleFound(BaseModel):
    where: str
    value: str = ""
    left_out: str = ""


class ExamplesReview(BaseModel):
    """What keeping a description's examples would keep, and what it would leave out."""

    source: str = Field(description="The file the examples were read from")
    kept: int
    left_out: int
    shown_kept: list[ExampleFound]
    shown_left_out: list[ExampleFound]
    operations: int
    operations_now: int
    spec: str = Field(default="", description="Where it was written, once it has been kept")
    change: Change | None = None


class Used(BaseModel):
    run_id: str
    requests: int
    operations: dict[str, int] = Field(description="Requests in the run, by operation id")


def _described(project: Project, app_id: str) -> tuple[App, Described]:
    app = _app(_manifest(project), app_id)
    if app.described is None:
        raise MirrorError(
            f"{app_id} is not built from a description.",
            "Only a system simulated from an OpenAPI file has groups and operations to show.",
            "Run: mirror system list",
        )
    return app, app.described


def _loaded(project: Project, app: App, said: Described) -> tuple[Any, dict[str, Any]]:
    described = said.model_dump()
    return (
        described_document(project.root, app.id, described),
        load_described(project.root, app.id, described),
    )


def inside(project: Project, app_id: str) -> Inside:
    app, said = _described(project, app_id)
    doc, compiled = _loaded(project, app, said)
    return Inside(id=app.id, hostname=app.hostname, **described_overview(doc, compiled))


def operation(project: Project, app_id: str, op_id: str) -> Operation:
    app, said = _described(project, app_id)
    doc, compiled = _loaded(project, app, said)
    found = described_operation(doc, compiled, op_id)
    if found is None:
        raise MirrorError(
            f"{app_id} has no operation called {op_id!r}.",
            "An operation is named by its id, as the list of operations gives it.",
            f"Run: mirror system show {app_id} --surfaces",
        )
    return Operation(**found)


def _names(compiled: dict[str, Any], op_id: str) -> set[str]:
    op = next((o for o in compiled["operations"] if o["id"] == op_id), None)
    if op is None:
        raise MirrorError(
            f"There is no operation called {op_id!r}.",
            "An operation is named by its id, as the list of operations gives it.",
            "Choose one from the list.",
        )
    return {op["id"], f"{op['method']} {op['path']}"}


def set_behaviour(project: Project, app_id: str, op_id: str, entry: dict[str, Any]) -> Change:
    """Say what an operation does beyond its shape, in mirror.yaml: for one that acts on a
    record, the fields it sets and the changes it allows; for one that keeps nothing, the
    answer it gives. It replaces what was said for that operation before."""
    app, said = _described(project, app_id)
    _doc, compiled = _loaded(project, app, said)
    names = _names(compiled, op_id)
    wanted = Behavior.model_validate({**entry, "on": op_id}).model_dump(
        exclude_defaults=True, mode="json"
    )
    if set(wanted) == {"on"}:
        raise MirrorError(
            "Nothing was said for the operation to do.",
            "Give fields it sets, changes it allows, or the answer it gives.",
            "To take away what was said before, remove it.",
        )
    kept = [
        b.model_dump(exclude_defaults=True, mode="json") for b in said.behavior if b.on not in names
    ]
    described = {**said.model_dump(), "behavior": [*kept, wanted]}
    load_described(project.root, app.id, described)  # refused here, before anything is written
    before = next((b for b in said.behavior if b.on in names), None)

    def edit(data: Any) -> None:
        for one in data["apps"]:
            if one["id"] == app_id:
                listed = [
                    b for b in one["described"].get("behavior", []) if b.get("on") not in names
                ]
                one["described"]["behavior"] = [*listed, wanted]

    edit_manifest(project, edit)
    return Change(
        kind="system",
        target=app_id,
        what=f"{app_id}: what {op_id} does was {'changed' if before else 'set'}",
        before=before.model_dump(exclude_defaults=True, mode="json") if before else None,
        after=wanted,
        applies="rebuild",
    )


def remove_behaviour(project: Project, app_id: str, op_id: str) -> Change:
    app, said = _described(project, app_id)
    _doc, compiled = _loaded(project, app, said)
    names = _names(compiled, op_id)
    before = next((b for b in said.behavior if b.on in names), None)
    if before is None:
        raise MirrorError(
            f"Nothing is said for {op_id} beyond its shape.",
            "Nothing was changed.",
            "Choose an operation that has a behaviour set.",
        )

    def edit(data: Any) -> None:
        for one in data["apps"]:
            if one["id"] == app_id:
                listed = [
                    b for b in one["described"].get("behavior", []) if b.get("on") not in names
                ]
                if listed:
                    one["described"]["behavior"] = listed
                else:
                    one["described"].pop("behavior", None)

    edit_manifest(project, edit)
    return Change(
        kind="system",
        target=app_id,
        what=f"{app_id}: {op_id} answers by its shape again",
        before=before.model_dump(exclude_defaults=True, mode="json"),
        after=None,
        applies="rebuild",
    )


def examples_source(project: Project, app_id: str) -> Path | None:
    """The file a system's description was last imported from, if it is still there: an
    import keeps what it read in the world's `imports/` folder, or reads it in place."""
    from mirrordimensions.service import imports as imports_svc

    _, said = _described(project, app_id)
    kept = project.root / said.spec
    head = ""
    try:
        with kept.open(encoding="utf-8", errors="replace") as handle:
            head = handle.readline()
    except OSError:
        pass
    found = [Path(s.path) for s in imports_svc.read_sources(project, "openapi") if s.path]
    found = [p for p in found if p.is_file()]
    named = [p for p in found if p.name in head]
    if named:
        return named[-1]
    return found[0] if len(found) == 1 else None


def _reason(value: str, name: str) -> str:
    from mirrordimensions.importers.scrub import person_like, secret_like

    if secret_like(value, name):
        return "It looks like a secret"
    if person_like(value, name):
        return "It looks like a person's details"
    return ""


def _unwanted(value: str, name: str) -> bool:
    # As an import decides it: names of fields and of operations are shapes; values that
    # could be a credential or reach a person are not kept.
    if name in ("name", "operationId", "summary", "url", "$ref", "type", "format", "in"):
        return False
    return bool(_reason(value, ""))


def keep_examples(
    project: Project, app_id: str, source: Path | None = None, *, write: bool = False
) -> ExamplesReview:
    """Read a description again and keep its examples with its shapes, so that an operation
    answers with the example its description gives. An example is left out when any part
    of it looks like a secret or like a person's details. With `write` false nothing is
    changed: what would be kept and left out is returned for review."""
    app, said = _described(project, app_id)
    path = source or examples_source(project, app_id)
    if path is None or not path.is_file():
        raise MirrorError(
            f"The file {app_id} was described from is not known."
            if path is None
            else f"There is no file at {path}.",
            "Its examples are read from the description as it was given, not from the "
            "world's copy, which may hold its shapes only.",
            "Give the description again: a file, an https address, or its text.",
        )
    kept, found = description_with_examples(read_description(path), _unwanted, _reason)
    compiled = compile_description(kept, path.name)
    check_behavior(
        compiled,
        [b.model_dump(exclude_defaults=True, mode="json") for b in said.behavior],
        app_id,
    )
    now = load_described(project.root, app.id, said.model_dump())
    ok = [f for f in found if not f["left_out"]]
    out = [f for f in found if f["left_out"]]
    review = ExamplesReview(
        source=str(path),
        kept=len(ok),
        left_out=len(out),
        shown_kept=[ExampleFound(**f) for f in ok[:SHOWN]],
        shown_left_out=[ExampleFound(**f) for f in out[:SHOWN]],
        operations=len(compiled["operations"]),
        operations_now=len(now["operations"]),
    )
    if not write:
        return review
    if not ok:
        raise MirrorError(
            f"{path.name} holds no example that can be kept.",
            f"It gives {len(found)}, and each looks like a secret or a person's details."
            if found
            else "It gives none.",
            "Say what an operation answers under behavior: in mirror.yaml instead.",
        )
    text = StringIO()
    writer = YAML()
    writer.default_flow_style = False
    writer.dump(kept, text)  # pyright: ignore[reportUnknownMemberType]
    kept_as = f"specs/{app_id}-with-examples.yaml"
    make_dir(project.root / "specs")
    write_text(
        project.root / kept_as,
        f"# {app_id}, as read from {path.name}: its shapes and {len(ok)} example(s).\n"
        f"# Descriptions and contacts were left out, and {len(out)} example(s) that looked like\n"
        "# a secret or a person's details. Edit it here; the world is built from this file.\n"
        + text.getvalue(),
    )
    before = said.spec

    def edit(data: Any) -> None:
        for one in data["apps"]:
            if one["id"] == app_id:
                one["described"]["spec"] = kept_as

    edit_manifest(project, edit)
    review.spec = kept_as
    review.change = Change(
        kind="system",
        target=app_id,
        what=f"{app_id}: {len(ok)} example(s) kept from its description",
        before=before,
        after=kept_as,
        applies="rebuild",
    )
    return review


def used_in_run(project: Project, app_id: str, run_id: str) -> Used:
    """The operations of a system that a run's requests reached, with how many each."""
    from mirrordimensions.service.runs import run_dir
    from mirrordimensions.trace import timeline

    app, _said = _described(project, app_id)
    counts: dict[str, int] = {}
    total = 0
    for event in timeline.load(run_dir(project, run_id) / "events.jsonl").events:
        data = event.get("data")
        if event.get("type") != "http.exchange" or not isinstance(data, dict):
            continue
        host = str(data.get("host") or "").split(":")[0].lower()  # pyright: ignore[reportUnknownArgumentType, reportUnknownMemberType]
        where = data.get("where")  # pyright: ignore[reportUnknownVariableType, reportUnknownMemberType]
        if host != app.hostname.lower() or not isinstance(where, dict):
            continue
        surface = str(where.get("surface") or "")  # pyright: ignore[reportUnknownArgumentType, reportUnknownMemberType]
        if surface:
            counts[surface] = counts.get(surface, 0) + 1
            total += 1
    return Used(run_id=run_id, requests=total, operations=counts)
