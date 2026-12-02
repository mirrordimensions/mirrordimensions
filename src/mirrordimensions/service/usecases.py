# SPDX-License-Identifier: Apache-2.0
"""The built-in use cases for a world's industry (decision 0035): what they are, whether
the world is set up for them, and setting it up."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel

from mirrordimensions.config.loader import load_model
from mirrordimensions.config.manifest import Manifest
from mirrordimensions.errors import MirrorError
from mirrordimensions.hostos.files import make_dir, write_text
from mirrordimensions.network import sandbox
from mirrordimensions.project import Project
from mirrordimensions.usecases import catalog
from mirrordimensions.usecases.model import UseCases


class UseCase(BaseModel):
    id: str
    title: str
    kind: str
    tests: str
    situation: str


class UseCaseList(BaseModel):
    industry: str
    industry_name: str
    own: bool  # the industry has use cases of its own, not the general ones
    desk_id: str
    desk_title: str
    desk_host: str
    case: str
    cases: str
    ready: bool  # the world holds the desk
    built: bool
    grants: dict[str, str]
    setup: str
    use_cases: list[UseCase]


def _manifest(project: Project) -> Manifest:
    manifest, problems = load_model(project.manifest_path, Manifest)
    if manifest is None:
        raise MirrorError(
            "mirror.yaml is not valid.",
            problems[0].render() if problems else "",
            "Run: mirror validate",
        )
    return manifest


def _desk_app(manifest: Manifest) -> Any:
    return next(
        (a for a in manifest.apps if a.described is not None and a.described.role == "desk"),
        None,
    )


def for_world(manifest: Manifest) -> UseCases:
    return catalog.for_industry(manifest.company.industry)


def list_usecases(project: Project) -> UseCaseList:
    manifest = _manifest(project)
    cases = for_world(manifest)
    _, shown = catalog.industry_of(manifest.company.industry)
    app = _desk_app(manifest)
    d = cases.desk
    return UseCaseList(
        industry=cases.slug,
        industry_name=shown,
        own=cases.slug != catalog.GENERAL,
        desk_id=app.id if app else d.id,
        desk_title=d.title,
        desk_host=app.hostname if app else f"{d.id}.{manifest.company.domain}",
        case=d.case,
        cases=d.cases,
        ready=app is not None,
        built=app is not None and (project.state_dir / "world.json").is_file(),
        grants=catalog.grants(cases),
        setup=catalog.SETUP,
        use_cases=[
            UseCase(
                id=job.id,
                title=catalog.title(cases, job.id),
                kind=job.kind,
                tests=job.tests,
                situation=str(getattr(cases.jobs, job.part).model_dump().get("subject", ""))
                or str(getattr(cases.jobs, job.part).model_dump().get("report", "")),
            )
            for job in catalog.JOBS
        ],
    )


def setup(project: Project) -> dict[str, Any]:
    """Add the industry's work queue to the world: its description and waiting work are
    written into the world's folder, and the system into mirror.yaml. Nothing else in the
    file changes. The world is then built with `mirror world create`."""
    from mirrordimensions.service import worlddef

    manifest = _manifest(project)
    cases = for_world(manifest)
    d = cases.desk
    from mirrordimensions.usecases import tools

    domain = manifest.company.domain
    has_tools = any(a.id == tools.app_id(d) for a in manifest.apps)
    if _desk_app(manifest) is not None:
        if has_tools:
            raise MirrorError(
                "This world already has the work queue for the use cases.",
                f"It is {_desk_app(manifest).id}, with its tools ({tools.app_id(d)}).",
                "List the use cases: mirror usecase list",
            )
        # A world set up before the queue had tools: add them alone.
        worlddef.add_app_lines(project, catalog.tool_lines(cases, domain))
        for rel, text in catalog.tool_files(cases, domain).items():
            make_dir((project.root / rel).parent)
            write_text(project.root / rel, text)
        return {
            "id": d.id,
            "title": d.title,
            "hostname": f"{d.id}.{domain}",
            "cases": d.cases,
            "waiting": len(cases.backlog),
            "grants": catalog.grants(cases),
            "tools": tools.app_id(d),
            "use_cases": [job.id for job in catalog.JOBS],
        }
    if any(a.id == d.id for a in manifest.apps):
        raise MirrorError(
            f"The world already has a system called {d.id}.",
            f"The use cases for this industry run on a work queue of that name ({d.title}).",
            f"Rename the existing system's id in mirror.yaml, then run: {catalog.SETUP}",
        )
    host = f"{d.id}.{manifest.company.domain}"
    if any(a.hostname.lower() == host for a in manifest.apps):
        raise MirrorError(
            f"The world already has a system at {host}.",
            "The work queue would take that hostname.",
            f"Change the existing system's hostname in mirror.yaml, then run: {catalog.SETUP}",
        )
    worlddef.add_app_lines(
        project,
        catalog.app_lines(cases, domain) + ([] if has_tools else catalog.tool_lines(cases, domain)),
    )
    for rel, text in catalog.files_for(cases, manifest.company.domain).items():
        make_dir((project.root / rel).parent)
        write_text(project.root / rel, text)
    return {
        "id": d.id,
        "title": d.title,
        "hostname": host,
        "cases": d.cases,
        "waiting": len(cases.backlog),
        "grants": catalog.grants(cases),
        "tools": tools.app_id(d),
        "use_cases": [job.id for job in catalog.JOBS],
    }


def values(manifest: Manifest, plan: sandbox.Plan, scenario_id: str) -> dict[str, str]:
    """What a use case's scenario is filled with in this world. Refused, with how to set
    it up, where the world has no work queue."""
    cases = for_world(manifest)
    app = next(
        (a for a in plan.apps if a.described is not None and a.described.get("role") == "desk"),
        None,
    )
    if app is None or app.described is None:
        raise MirrorError(
            f"This world has no {cases.desk.title} for the use case to run on.",
            "The built-in use cases work on a work queue, which a world has once it is set up.",
            f"Run: {catalog.SETUP}, then mirror world create",
        )
    if cases.desk.path not in app.described["collections"]:
        raise MirrorError(
            f"The work queue in this world ({app.id}) was set up for another industry.",
            f"This world's industry keeps {cases.desk.cases}; the queue does not.",
            f"Remove {app.id} from mirror.yaml, then run: {catalog.SETUP}",
        )
    return catalog.values(cases, scenario_id, app.id)
