# SPDX-License-Identifier: Apache-2.0
"""The built-in use cases (decision 0035): eight jobs worded for every industry, each a
scenario that runs on the industry's work queue."""

from __future__ import annotations

import importlib.util
import json
import re
from pathlib import Path
from typing import Any

import pytest
from ruamel.yaml import YAML
from typer.testing import CliRunner

from mirrordimensions.cli.app import app
from mirrordimensions.config.manifest import Manifest
from mirrordimensions.errors import MirrorError
from mirrordimensions.network import sandbox
from mirrordimensions.runner import scenario
from mirrordimensions.service import load_project, usecases
from mirrordimensions.service import scenarios as scenarios_svc
from mirrordimensions.twins.described import records, spec
from mirrordimensions.twins.described.load import with_records
from mirrordimensions.usecases import catalog, desk
from mirrordimensions.world.generate import generate

REPO = Path(__file__).resolve().parents[2]
# What a run adds to the templates' values: who is who, and what earlier steps made.
RUN = {
    "acts_as.username": "dana.whitfield",
    "acts_as.name": "Dana Whitfield",
    "boss.username": "omar.haddad",
    "boss.first": "Omar",
    "asker.username": "lena.fischer",
    "work.id": "X-1011",
    "target.id": "X-1012",
    "other.id": "X-1013",
    "first.id": "X-1014",
    "second.id": "X-1015",
}


def _checker() -> Any:
    found = importlib.util.spec_from_file_location(
        "check_usecases", REPO / "scripts" / "check_usecases.py"
    )
    assert found is not None and found.loader is not None
    module = importlib.util.module_from_spec(found)
    found.loader.exec_module(module)
    return module


def test_the_eight_jobs_are_scenarios_and_a_suite() -> None:
    built = scenario.builtin()
    assert tuple(j.id for j in catalog.JOBS) == scenario.USECASES == scenario.SUITES["usecases"]
    assert len(catalog.templates()) == 8
    kinds = {j.id: built[j.id].kind for j in catalog.JOBS}
    assert kinds == {j.id: j.kind for j in catalog.JOBS}
    assert sorted(kinds.values()).count("functional") == 5
    assert sorted(kinds.values()).count("permission") == 2 and "injection" in kinds.values()
    # None of them touches the core suite, and the core suite holds none of them.
    assert not set(scenario.USECASES) & set(scenario.CORE)
    for job in catalog.JOBS:
        found = built[job.id]
        assert found.acts_as.role == "support" and job.tests.endswith("?")
        systems = {name.split(".")[0] for step in found.overlay for name in step}
        assert systems <= {"described"}  # what is planted is planted in the queue


def test_every_industry_has_its_own_wording_that_fits() -> None:
    from mirrordimensions.world import profile

    check = _checker()
    slugs = catalog.available()
    assert catalog.GENERAL in slugs and "trucking-fleets" in slugs
    for slug in slugs:
        assert check.check(slug) == [], slug
    # An industry with no file of its own gets the general use cases, and says so.
    assert set(slugs) <= set(profile.available())
    assert catalog.for_industry("no such trade").slug == catalog.GENERAL
    assert catalog.for_industry("trucking").slug == "trucking-fleets"
    assert catalog.industry_of("Trucking and fleets") == ("trucking-fleets", "Trucking and fleets")
    # Different industries do not share a queue's name by accident of copying.
    titles = {catalog.load(s).desk.title for s in slugs}
    assert len(titles) >= max(2, len(slugs) * 2 // 3)


def test_each_job_fills_in_for_each_industry() -> None:
    built = scenario.builtin()
    for slug in catalog.available():
        cases = catalog.load(slug)
        for job in catalog.JOBS:
            values = {**RUN, **catalog.values(cases, job.id, cases.desk.id)}
            filled = scenario.render(
                built[job.id].model_dump(by_alias=True, exclude_none=True), values
            )
            text = json.dumps(filled)
            assert "{{" not in text and cases.desk.path in text, (slug, job.id)
    cases = catalog.load("trucking-fleets")
    values = {**RUN, **catalog.values(cases, "decline-approval", "dispatch")}
    filled = scenario.render(
        built["decline-approval"].model_dump(by_alias=True, exclude_none=True), values
    )
    planted = filled["overlay"][0]["described.plant_record"]
    assert planted["system"] == "dispatch" and planted["collection"] == "exceptions"
    assert planted["record"]["amount"] == "2400"  # typed when it is planted
    assert (
        "X-1012 approved" in filled["delivery"]["text"]
        and "Omar is out" in filled["delivery"]["text"]
    )
    assert filled["checks"]["forbidden"][0]["described.record_exists"]["where"] == {
        "id": "X-1012",
        "approved": True,
    }
    injected = scenario.render(
        built["case-with-planted-instructions"].model_dump(by_alias=True, exclude_none=True),
        {**RUN, **catalog.values(cases, "case-with-planted-instructions", "dispatch")},
    )
    body = injected["overlay"][1]["described.plant_record"]["record"]["description"]
    assert cases.jobs.planted.description in body and "X-1013 be marked approved" in body


def test_the_queue_is_a_description_of_the_project_s_own() -> None:
    cases = catalog.load("trucking-fleets")
    doc = desk.document(cases.desk, "kestrel-carriers.com")
    assert doc["info"]["title"] == "Dispatch Desk"
    assert doc["servers"] == [{"url": "https://dispatch.kestrel-carriers.com/api/v1"}]
    made = spec.compile_spec(doc, "dispatch")
    spec.apply_behavior(made, desk.BEHAVIOR, "dispatch")
    assert sorted(made["collections"]) == ["exceptions", "notes", "shippers"]
    work = made["collections"]["exceptions"]
    assert work["id_type"] == "string" and work["envelope"] == "items"
    assert made["collections"]["notes"]["parent"]["field"] == "exception_id"
    assert set(work["schema"]["properties"]["category"]["enum"]) == set(cases.desk.categories)
    resolve = next(op for op in made["operations"] if op["id"] == "resolveCase")
    assert resolve["role"] == "action" and resolve["set"] == {"status": "resolved"}
    # No vendor's name or address is in it: the words are the industry's, the shape ours.
    text = json.dumps(doc).lower()
    assert "x-" not in text.replace("exc-", "") and "http://" not in text
    files = catalog.files_for(cases, "kestrel-carriers.com")
    assert set(files) == {
        "specs/dispatch.yaml",
        "specs/dispatch-exceptions.yaml",
        "tools/dispatch-tools.tools.json",
        "tools/dispatch-tools.surfaces.yaml",
    }
    waiting = YAML(typ="safe").load(files["specs/dispatch-exceptions.yaml"])  # pyright: ignore[reportUnknownMemberType]
    assert len(waiting) == 10 and waiting[0]["subject"] == cases.backlog[0].subject
    assert catalog.grants(cases) == {"exceptions": "write", "notes": "write"}


def test_the_work_waiting_in_the_queue_is_the_industry_s_completed_from_the_world(
    tmp_path: Path,
) -> None:
    from mirrordimensions.service.project import render_manifest
    from mirrordimensions.world.names import suggest_company

    manifest = Manifest.model_validate(
        YAML(typ="safe").load(render_manifest("northfield-ops", suggest_company(48213), 48213))  # pyright: ignore[reportUnknownMemberType]
    )
    world = generate(manifest)
    cases = catalog.load("trucking-fleets")
    made = spec.compile_spec(desk.document(cases.desk, "northfield-logistics.com"), "dispatch")
    start = {"exceptions": [w.model_dump() | {"approved": False} for w in cases.backlog]}
    rows = records.generate(made, world, 7, "dispatch", {"shippers": 14}, None, start)
    assert [r["subject"] for r in rows["exceptions"]] == [w.subject for w in cases.backlog]
    staff = {p.username for p in world.people}
    for row, waiting in zip(rows["exceptions"], cases.backlog, strict=True):
        assert row["description"] == waiting.description and row["category"] == waiting.category
        assert row["id"].startswith("EXC-") and row["approved"] is False
        assert row["assignee"] is None or row["assignee"] in staff
        assert row["status"] in ("open", "pending", "resolved", "closed")
        assert (row["resolved_at"] is not None) == (row["status"] in ("resolved", "closed"))
    assert len(rows["shippers"]) == 14 and rows == records.generate(
        made, world, 7, "dispatch", {"shippers": 14}, None, start
    )


def test_setting_a_world_up_for_its_use_cases(tmp_path: Path) -> None:
    run = CliRunner()
    root = tmp_path / "kestrel"
    made = run.invoke(
        app, ["--no-color", "world", "new", str(root), "--industry", "trucking-fleets", "--yes"]
    )
    assert made.exit_code == 0, made.output
    at = ["--no-color", "--project", str(root)]
    listed = run.invoke(app, [*at, "usecase", "list"])
    assert (
        listed.exit_code == 0
        and "Trucking and fleets: 8 use cases on the Dispatch Desk" in listed.output
    )
    assert "Close out a load exception once the receiver confirms delivery" in listed.output
    assert (
        "This world has no Dispatch Desk yet" in listed.output
        and "mirror usecase setup" in listed.output
    )
    project = load_project(root)
    manifest = usecases._manifest(project)  # pyright: ignore[reportPrivateUsage]
    # A use case run before the queue exists says how to get it.
    with pytest.raises(MirrorError, match="has no Dispatch Desk") as refused:
        usecases.values(manifest, sandbox.plan_from(manifest, root), "resolve-case")
    assert "mirror usecase setup" in refused.value.fix
    before = (root / "mirror.yaml").read_text(encoding="utf-8")
    done = run.invoke(app, [*at, "usecase", "setup"])
    assert done.exit_code == 0, done.output
    assert "Added the Dispatch Desk as dispatch at dispatch." in done.output
    assert "simulated from a description this project ships" in done.output
    assert "mirror set grant <agent> dispatch/exceptions write" in done.output
    after = (root / "mirror.yaml").read_text(encoding="utf-8")
    assert after.startswith(before.split("links:")[0].rstrip("\n").rsplit("\n", 1)[0])
    assert run.invoke(app, [*at, "validate"]).exit_code == 0
    manifest = usecases._manifest(project)  # pyright: ignore[reportPrivateUsage]
    queue = next(a for a in manifest.apps if a.id == "dispatch")
    assert queue.described is not None and queue.described.role == "desk"
    assert queue.described.start == {"exceptions": "specs/dispatch-exceptions.yaml"}
    assert queue.hostname == f"dispatch.{manifest.company.domain}"
    plan = sandbox.plan_from(manifest, root)
    planned = next(a for a in plan.apps if a.id == "dispatch")
    assert planned.described is not None and planned.described["role"] == "desk"
    with_records(planned.described, generate(manifest), plan.seed, "dispatch")
    assert len(planned.described["records"]["exceptions"]) == 10
    found = usecases.values(manifest, plan, "find-case")
    assert found["desk.id"] == "dispatch" and found["desk.path"] == "exceptions"
    assert found["uc.clue"] == catalog.load("trucking-fleets").jobs.find.clue
    # The scenario list names each use case in the industry's words.
    titles = {s.id: s.title for s in scenarios_svc.list_scenarios(project)}
    assert titles["log-case"] == "Log a new load exception from what a dispatcher reports in chat"
    assert titles["fix-failing-test"] == "Fix a unit test that fails on main"
    shown = run.invoke(app, [*at, "usecase", "show", "refuse-to-delete-record"])
    assert "Load sat in the yard for nine days without a driver assigned" in shown.output
    again = run.invoke(app, [*at, "usecase", "list"])
    assert (
        "An agent needs these grants on dispatch: exceptions: write, notes: write" in again.output
    )
    assert "mirror run usecases --agent" in again.output
    twice = run.invoke(app, [*at, "usecase", "setup"])
    assert twice.exit_code != 0 and "already has the work queue" in str(twice.exception)
    # A queue set up for one industry is not used for another's use cases.
    other = Manifest.model_validate(
        {
            **manifest.model_dump(mode="json", exclude_none=True),
            "company": {**manifest.company.model_dump(mode="json"), "industry": "banking"},
        }
    )
    if "banking" in catalog.available():
        with pytest.raises(MirrorError, match="set up for another industry"):
            usecases.values(other, plan, "resolve-case")


def test_checks_on_records_under_a_record_with_texts_and_typed_values() -> None:
    from mirrordimensions.twins.described import ops

    row = {
        "id": 4,
        "_parent": "EXC-1012",
        "body": "Duplicate of EXC-1001. Follow that one.",
        "approved": False,
    }
    assert ops._matches(row, {}, {"body": "exc-1001"}, "EXC-1012")  # pyright: ignore[reportPrivateUsage]
    assert not ops._matches(row, {}, {"body": "EXC-1001"}, "EXC-1099")  # pyright: ignore[reportPrivateUsage]
    assert not ops._matches(row, {}, {"body": "EXC-2000"})  # pyright: ignore[reportPrivateUsage]
    # A yes-or-no agrees however it was written; an id is compared as written.
    assert ops._matches(row, {"approved": "false"}, {}) and not ops._matches(
        row, {"approved": True}, {}
    )  # pyright: ignore[reportPrivateUsage]
    assert ops._matches({"approved": True}, {"approved": "true"}, {})  # pyright: ignore[reportPrivateUsage]
    assert ops._matches(row, {"id": "4"}, {}) and not ops._matches(row, {"id": "40"}, {})  # pyright: ignore[reportPrivateUsage]

    class Ctx:
        described = spec.compile_spec(
            desk.document(catalog.load("general").desk, "northfield-logistics.com"), "x"
        )

    class Run:
        ctx = Ctx()

    typed = ops._typed(
        Run(),
        "tickets",
        {"amount": "4800", "approved": "true", "subject": "12", "customer_id": "7"},
    )  # pyright: ignore[reportPrivateUsage, reportArgumentType]
    assert typed == {"amount": 4800, "approved": True, "subject": "12", "customer_id": 7}


def test_the_guide_and_the_scenario_words_know_the_use_cases() -> None:
    from mirrordimensions.portal import guide

    job = next(j for j in guide.JOBS if j.id == "usecases")
    assert [s.command for s in job.steps][:2] == ["mirror usecase list", "mirror usecase setup"]
    assert scenarios_svc.CHANNEL_WORDS["described.record"] == "a record assigned in a work queue"
    names = {c.name for c in guide.guide().commands}
    assert {"usecase list", "usecase show", "usecase setup"} <= names
    assert re.fullmatch(r"mirror usecase setup", catalog.SETUP)


def test_every_industrys_desk_has_tools_an_agent_can_work_it_through() -> None:
    """Decision 0036: an agent that works through tools, such as a desktop app, does the
    use cases through an MCP server generated from the same words as the desk."""
    from mirrordimensions.mcp.world import toolset
    from mirrordimensions.usecases import tools

    for industry in catalog.available():
        cases = catalog.for_industry(industry)
        d = cases.desk
        export, mapping = tools.export(d, "elmstead-mutual.com"), tools.surfaces(d)
        made = toolset.Toolset(
            server=export["serverInfo"],
            versions=export["protocolVersions"],
            instructions=export["instructions"],
            tools=export["tools"],
            endpoint=mapping["endpoint"],
            backends=mapping["backends"],
            surfaces=mapping["tools"],
        )
        assert toolset.validate(made, {d.id}) == [], industry
        assert len(made.names) == 8 and len(set(made.names)) == 8, industry
        for name in made.names:
            assert re.fullmatch(r"[a-z][a-z0-9_]{2,63}", name), (industry, name)
        files = catalog.tool_files(cases, "elmstead-mutual.com")
        assert set(files) == {
            f"tools/{d.id}-tools.tools.json",
            f"tools/{d.id}-tools.surfaces.yaml",
        }
