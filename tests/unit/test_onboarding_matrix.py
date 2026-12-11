# SPDX-License-Identifier: Apache-2.0
"""Every way an agent can be created (decision 0036), each taken through all six steps to
a complete agent file, or to the refusal it should get.

The axes: where it runs (sealed, desktop), which program (the catalogue's nine and one of
your own), what job (engineer, the desk, your own brief), and the world it is created in
(with and without the industry's work queue, and with no model route, one, or several)."""

from __future__ import annotations

import itertools
import shutil
from pathlib import Path
from typing import Any

import pytest
from test_onboard import (  # pyright: ignore[reportMissingImports, reportUnknownVariableType]
    project,  # noqa: F401  (the fixture)
)
from typer.testing import CliRunner

from mirrordimensions.cli.app import app
from mirrordimensions.config.agent import Agent
from mirrordimensions.config.loader import load_model
from mirrordimensions.errors import MirrorError
from mirrordimensions.project import Project
from mirrordimensions.service import onboard, programs, usecases
from mirrordimensions.world.denylist import findings

CATALOGUE = programs.catalogue()
SEALED = [k for k, s in CATALOGUE.items() if s.sealed]
NO_RECIPE = [k for k, s in CATALOGUE.items() if not s.sealed]
DESKTOP = [k for k, s in CATALOGUE.items() if s.desktop]
NO_APP = [k for k, s in CATALOGUE.items() if not s.desktop]
JOBS = ["engineer", "desk", "own"]
ROUTES: list[tuple[str, ...]] = [
    (),
    ("anthropic",),
    ("openai",),
    ("gemini",),
    ("anthropic", "openai", "gemini"),
]
CUSTOM = programs.Custom(
    install='npm install -g --prefix /opt/tools "field-agent@3.1.0"',
    run='exec field-agent --unattended "$(cat "$ASSIST_BRIEF")"',
    provider="openai",
)
BRIEF = "Answer what you are asked in chat, then stop."


def _world(
    base: Project, tmp_path: Path, name: str, *, desk: bool, routes: tuple[str, ...]
) -> Project:
    """A copy of the base world, with the work queue and model routes this case has."""
    root = tmp_path / name
    shutil.copytree(base.root, root)
    made = Project(root=root)
    if desk:
        usecases.setup(made)
    for provider in routes:
        # From the catalogue of model services, as the Model step and `mirror model add` do.
        onboard.add_model_route(made, "cloud", service=provider)
    return made


def _finish(made: Project, name: str, draft: onboard.AgentDraft, *, role: str) -> Agent:
    """Answer the steps that are left, as the portal does, and load the finished file."""
    remote = draft.fields.get("mode") == "remote"
    if draft.step <= 1:
        draft = onboard.update_draft(made, name, 1, {"reduced_guarantees": "accepted"})
    onboard.update_draft(made, name, 2, {"model": draft.fields.get("model") or "none"})
    onboard.update_draft(made, name, 3, {"acts_as": {"role": role}})
    grants = onboard.role_defaults(made, role, mode="remote" if remote else None)
    onboard.update_draft(made, name, 4, {"grants": grants})
    wake: dict[str, Any] = draft.fields.get("wake") or {"type": "poll"}
    done = onboard.update_draft(made, name, 5, {"wake": wake})
    assert "status" not in done.fields, name  # steps 1 to 5 answered: the file is complete
    agent, problems = load_model(made.agents_dir / f"{name}.yaml", Agent)
    assert agent is not None, problems
    return agent


def _serves(made: Project, providers: list[str]) -> tuple[str | None, str]:
    """The route a program should be given, and the API it speaks to it: a route whose own
    API it speaks, else one that serves it as a second API, else none yet."""
    models = programs._manifest(made).models  # pyright: ignore[reportPrivateUsage]
    for m in models:
        if m.provider in providers:
            return m.name, m.provider
    for m in models:
        second = next((a.provider for a in m.also if a.provider in providers), None)
        if second:
            return m.name, second
    return None, providers[0]


@pytest.mark.parametrize("desk", [False, True], ids=["no-desk", "desk"])
@pytest.mark.parametrize("routes", ROUTES, ids=lambda r: "+".join(r) or "no-route")
def test_every_sealed_program_and_job(
    project: Project,  # noqa: F811
    tmp_path: Path,
    desk: bool,
    routes: tuple[str, ...],
) -> None:
    made = _world(project, tmp_path, "w", desk=desk, routes=routes)
    count = 0
    for program, job in itertools.product([*SEALED, programs.OTHER], JOBS):
        name = f"a-{program}-{job}"
        custom = CUSTOM if program == programs.OTHER else None
        providers = [CUSTOM.provider] if custom else CATALOGUE[program].sealed.providers  # type: ignore[union-attr]
        brief = BRIEF if job == "own" else None
        if job == "desk" and not desk:
            with pytest.raises(MirrorError, match="cannot do that job"):
                onboard.draft_agent(made, name, program=program, job=job, custom=custom)
            assert not (made.agents_dir / f"{name}.yaml").exists(), name
            continue
        draft = onboard.draft_agent(
            made, name, program=program, job=job, brief=brief, custom=custom, terms=True
        )
        # Choosing the program answered how it connects.
        assert draft.step == 2, name
        role = "support" if job == "desk" else "engineer"
        agent = _finish(made, name, draft, role=role)
        count += 1
        assert agent.mode == "hosted" and agent.program == program and agent.via is None
        # A closed program carries the acceptance of its maker's terms; no other does.
        closed = program != programs.OTHER and CATALOGUE[program].closed is not None
        assert (agent.terms == "accepted") == closed, name
        assert agent.image == f"{name}:1" and agent.wake is not None
        assert agent.wake.command == ["/opt/assist/work.sh"]
        # The model is its own choice: a route of this world it can speak to, or none yet.
        route, api = _serves(made, providers)
        assert (agent.model, agent.env["ASSIST_PROVIDER"]) == (route, api), name
        folder = made.root / programs.FOLDER / name
        assert {p.name for p in folder.iterdir()} == {"Dockerfile", "work.sh", "brief.md"}
        told = (folder / "brief.md").read_text("utf-8")
        assert told == (BRIEF + "\n" if job == "own" else programs.brief_text(job)), name
        # What the job needs is what it is given, and nothing names a test.
        assert ("DESK_URL" in agent.env) == (job == "desk" or (job == "own" and desk)), name
        assert ("GITEA_URL" in agent.env) == (job != "desk"), name
        assert not findings(" ".join([*agent.env, agent.image or ""])), name
    expected = (len(SEALED) + 1) * (3 if desk else 2)
    assert count == expected


def test_what_cannot_be_sealed_is_refused_and_leaves_nothing(
    project: Project,  # noqa: F811
    tmp_path: Path,
) -> None:
    made = _world(project, tmp_path, "w", desk=True, routes=("anthropic",))
    cases: list[tuple[str, dict[str, Any], str]] = [
        *((p, {}, "no recipe") for p in NO_RECIPE),
        (programs.OTHER, {}, "install and run commands"),
        ("nonesuch", {}, "no agent program"),
        # A closed program, sealed, before its maker's terms are accepted.
        *((p, {}, "accept its maker's terms") for p in SEALED if CATALOGUE[p].closed),
        ("codex", {"job": "own"}, "needs its text"),
        ("codex", {"job": "nonesuch"}, "no job called"),
        ("codex", {"model": "nonesuch"}, "no model route called"),
        # A route it is told to use, which does not serve what it speaks.
        ("codex", {"model": "anthropic"}, "cannot call"),
    ]
    for number, (program, more, why) in enumerate(cases):
        name = f"refused-{number}"
        with pytest.raises(MirrorError, match=why):
            onboard.draft_agent(made, name, program=program, **more)
        assert not (made.agents_dir / f"{name}.yaml").exists(), (program, why)
    assert NO_RECIPE == ["grok-cli"]


@pytest.mark.parametrize("desk", [False, True], ids=["no-desk", "desk"])
def test_every_desktop_app(
    project: Project,  # noqa: F811
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    desk: bool,
) -> None:
    monkeypatch.setattr(programs, "mirror_command", lambda: "/opt/tools/bin/mirror")
    # Where an app keeps its settings depends on the computer: a Mac's, on every host.
    monkeypatch.setattr(programs, "host_os", lambda: "macos")
    made = _world(project, tmp_path, "w", desk=desk, routes=("anthropic",))
    for program in [*DESKTOP, *NO_APP, programs.OTHER]:
        name = f"d-{program}"
        if not desk:
            # No MCP server to come in through: said at once, nothing left behind.
            with pytest.raises(MirrorError, match="no MCP server"):
                onboard.draft_agent(made, name, program=program, where="desktop", accepted=True)
            assert not (made.agents_dir / f"{name}.yaml").exists()
            continue
        # Not accepted: it waits at step 1, and cannot go on until it is.
        waiting = onboard.draft_agent(made, name, program=program, where="desktop")
        assert waiting.step == 1 and waiting.fields["via"] == "local"
        with pytest.raises(MirrorError, match="must be accepted"):
            onboard.update_draft(made, name, 1, {})
        (made.agents_dir / f"{name}.yaml").unlink()
        draft = onboard.draft_agent(made, name, program=program, where="desktop", accepted=True)
        assert draft.step == 2
        agent = _finish(made, name, draft, role="support")
        assert agent.mode == "remote" and agent.via == "local" and agent.program == program
        assert agent.image is None and agent.build is None and agent.model is None
        assert agent.reduced_guarantees == "accepted"
        assert not (made.root / programs.FOLDER / name).exists()  # nothing to build
        server = usecases.for_world(programs._manifest(made)).desk.id + "-tools"  # pyright: ignore[reportPrivateUsage]
        assert server in agent.grants
        # Every app is told what to add; one with no documented settings gets the command.
        link = programs.connection(made, name, program, server)
        assert link.command[0] == "/opt/tools/bin/mirror" and link.command[-1] == name
        assert server in link.snippet and link.steps
        spec = CATALOGUE.get(program)
        how = spec.desktop.how if spec and spec.desktop else "command"
        if how == "config":
            assert link.snippet.lstrip().startswith("{") and link.file
        elif how == "yaml":
            assert link.snippet.startswith("mcp_servers:")
        elif spec and spec.desktop and spec.desktop.add:
            # Its own command for adding a server takes the mirror's command as the rest.
            start = spec.desktop.add.format(name=server)
            assert link.snippet.startswith(f"{start} /opt/tools/bin/mirror --project ")
            assert start.split()[0] in ("codex", "grok") and start.endswith(" --")
        else:
            assert link.snippet.startswith("/opt/tools/bin/mirror --project ")


def test_a_name_is_never_reused_for_a_different_agent(
    project: Project,  # noqa: F811
    tmp_path: Path,
) -> None:
    made = _world(project, tmp_path, "w", desk=True, routes=("anthropic", "openai"))
    onboard.draft_agent(made, "one", program="codex")
    for program, where in (("claude-code", "sealed"), ("codex", "desktop")):
        with pytest.raises(MirrorError, match="already exists"):
            onboard.draft_agent(made, "one", program=program, where=where, accepted=True)
    assert onboard.draft_agent(made, "one", program="codex").fields["program"] == "codex"
    assert onboard.draft_agent(made, "one").fields["program"] == "codex"  # resumed by name
    # One's own image, then a program under the same name.
    onboard.draft_agent(made, "two")
    with pytest.raises(MirrorError, match="already exists"):
        onboard.draft_agent(made, "two", program="codex")


@pytest.mark.parametrize(
    ("flags", "mode", "via"),
    [
        (["--program", "claude-code", "--accept-terms"], "hosted", None),
        (["--program", "codex", "--job", "desk"], "hosted", None),
        (["--program", "opencode", "--route", "anthropic"], "hosted", None),
        (["--program", "pi", "--brief", "BRIEF"], "hosted", None),
        (
            ["--program", "other", "--install", CUSTOM.install, "--run", CUSTOM.run],
            "hosted",
            None,
        ),
        (
            ["--program", "claude-code", "--where", "desktop", "--accept-reduced-guarantees"],
            "remote",
            "local",
        ),
        (
            ["--program", "muse-code", "--where", "desktop", "--accept-reduced-guarantees"],
            "remote",
            "local",
        ),
    ],
    ids=lambda v: "-".join(v[1:4:2]) if isinstance(v, list) else None,
)
def test_the_command_line_makes_the_same_agents(
    project: Project,  # noqa: F811
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    flags: list[str],
    mode: str,
    via: str | None,
) -> None:
    made = _world(project, tmp_path, "w", desk=True, routes=("anthropic", "openai"))
    brief = tmp_path / "brief.md"
    brief.write_text(BRIEF + "\n", encoding="utf-8")
    flags = [str(brief) if f == "BRIEF" else f for f in flags]
    role = "support" if "desk" in flags or via else "engineer"
    monkeypatch.chdir(made.root)
    result = CliRunner().invoke(
        app, ["agent", "new", "helper", *flags, "--role", role, "--no-check"]
    )
    assert result.exit_code == 0, result.output
    agent, problems = load_model(made.agents_dir / "helper.yaml", Agent)
    assert agent is not None, problems
    assert (agent.mode, agent.via) == (mode, via)
    assert agent.program == flags[1]
    if mode == "hosted":
        assert (made.root / programs.FOLDER / "helper" / "Dockerfile").is_file()
        assert agent.wake is not None and agent.wake.command == ["/opt/assist/work.sh"]
    else:
        assert agent.reduced_guarantees == "accepted" and agent.image is None
